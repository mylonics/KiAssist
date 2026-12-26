"""Values that can be bought, for the usual small circuits.

:func:`calculate` answers with real E-series values, how far off they are, the
worst case over the tolerances, and the formula with its numbers, so that the
user can check it.  What was not given but assumed is said too.
"""

from __future__ import annotations

import itertools
import math
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .impedance import CrossSection, line_of, solve_for
from .session import KiCadError
from .values import format_value, parse_value, rated_voltage

_E24 = (10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30, 33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91)
# The one value of IEC 60063 that is not the rounded power of ten.
_E192 = tuple(920 if n == 185 else round(100 * 10 ** (n / 192)) for n in range(192))

#: The steps of each series within a decade, from 1 to 10.
SERIES: Dict[str, Tuple[float, ...]] = {
    "E6": tuple(v / 10 for v in _E24[::4]),
    "E12": tuple(v / 10 for v in _E24[::2]),
    "E24": tuple(v / 10 for v in _E24),
    "E48": tuple(v / 100 for v in _E192[::4]),
    "E96": tuple(v / 100 for v in _E192[::2]),
    "E192": tuple(v / 100 for v in _E192),
}
#: The tolerance a series was made for, in percent.
_TOLERANCE = {"E6": 20.0, "E12": 10.0, "E24": 5.0, "E48": 2.0, "E96": 1.0, "E192": 0.5}
_SHOWN = 5

Corner = Tuple[float, float]


# ---------------------------------------------------------------- series


def nearest(value: float, series: str, count: int = 1) -> List[float]:
    """Return the values of *series* closest to *value*, the best first."""
    decade = math.floor(math.log10(value))
    steps = (step * 10.0 ** power for power in range(decade - 1, decade + 2) for step in SERIES[series])
    return [_tidy(step) for step in sorted(steps, key=lambda step: abs(math.log(step / value)))[:count]]


def _between(low: float, high: float, series: str) -> List[float]:
    powers = range(math.floor(math.log10(low)), math.floor(math.log10(high)) + 1)
    return [
        _tidy(step * 10.0 ** power) for power in powers for step in SERIES[series]
        if low * 0.999999 <= step * 10.0 ** power <= high * 1.000001
    ]


def _tidy(value: float) -> float:
    return float(f"{value:.6g}")


# ---------------------------------------------------------------- inputs


class _Inputs:
    """What was given, read as numbers, and what had to be assumed."""

    def __init__(self, kind: str, names: Sequence[str], given: Dict[str, Any]) -> None:
        self.kind = kind
        self.given = {name: value for name, value in given.items() if value is not None and value != ""}
        self.assumed: List[str] = []
        if unknown := sorted(self.given.keys() - set(names)):
            raise KiCadError(f"{kind} has no input {', '.join(unknown)}. Its inputs are {', '.join(names)}.")

    def has(self, name: str) -> bool:
        return name in self.given

    def amount(self, name: str, unit: str, why: str = "") -> Optional[float]:
        """Return an input in base units.  With *why* it has to be given."""
        if name not in self.given:
            if why:
                raise KiCadError(f"{self.kind} needs {name}: {why}.")
            return None
        text = str(self.given[name]).strip()
        value = parse_value(text)
        if value is None and unit == "V":
            value = rated_voltage(text)
        if value is None or value <= 0:
            raise KiCadError(f"{name} = {text!r} cannot be read. Write it like {_EXAMPLES[unit]}.")
        if value >= _TOO_MUCH.get(unit, math.inf):
            raise KiCadError(f"{name} = {text!r} would be {value:g} {unit}. Write the unit, like {_EXAMPLES[unit]}.")
        return value

    def percent(self, name: str, default: Optional[float] = None, why: str = "") -> float:
        """Return a tolerance as a fraction."""
        if name not in self.given:
            if default is None:
                return 0.0
            self.assumed.append(f"{name.replace('_', ' ')}: {default:g}%{why}")
            return default / 100
        try:
            value = float(str(self.given[name]).strip().rstrip("%").replace(",", "."))
        except ValueError:
            value = -1
        if not 0 <= value < 100:
            raise KiCadError(f"{name} = {self.given[name]!r} cannot be read. Write it in percent, like 1.")
        return value / 100

    def number(self, name: str, default: float, unit: str = "") -> float:
        if name not in self.given:
            self.assumed.append(f"{name.replace('_', ' ')}: {default:g}{unit}")
            return default
        match = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(?:°?\s*[CK](?:/W)?)?", str(self.given[name]).strip())
        if not match:
            raise KiCadError(f"{name} = {self.given[name]!r} cannot be read. Write a number, like {default:g}.")
        return float(match[1].replace(",", "."))

    def series(self, default: str, name: str = "series") -> str:
        chosen = str(self.given.get(name, default)).upper().replace(" ", "")
        chosen = chosen if chosen.startswith("E") else f"E{chosen}"
        if chosen not in SERIES:
            raise KiCadError(f"There is no series {self.given[name]!r}. The series are {', '.join(SERIES)}.")
        if name not in self.given:
            self.assumed.append(f"{name.replace('_', ' ')}: {default}")
        return chosen

    def tolerance(self, series: str, name: str = "tolerance") -> float:
        return self.percent(name, _TOLERANCE[series], f", usual for {series}")


_EXAMPLES = {"": "0.5", "V": "3.3V", "A": "20mA", "Ω": "4.7k", "F": "100nF", "H": "10uH", "Hz": "1kHz", "s": "300ns", "W": "1.2W"}
_TOO_MUCH = {"F": 1.0, "H": 100.0, "s": 10.0}


# --------------------------------------------------------------- results


def _corners(function: Callable[..., float], *values: Tuple[float, float]) -> Corner:
    """Return the lowest and highest result; each value comes with its tolerance."""
    found = [
        function(*corner) for corner in itertools.product(*((value * (1 - t), value * (1 + t)) for value, t in values))
    ]
    return min(found), max(found)


def _shown(value: float, unit: str) -> str:
    """Write a result; one without a unit is a plain ratio."""
    return format_value(value, unit, 4) if unit else f"{value:.4g}"


def _span(corner: Corner, unit: str) -> str:
    return f"{_shown(corner[0], unit)} to {_shown(corner[1], unit)}"


def _off(value: float, wanted: Optional[float]) -> Dict[str, float]:
    """Return the error in percent, when there is something to compare with."""
    return {} if wanted is None else {"error_percent": round(100 * (value / wanted - 1), 2) + 0.0}


def _ohms(value: float) -> str:
    return _shown(value, "Ω")


def _best(found: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return the results with the smallest error, each combination once.

    A result may say with ``_far`` how far it is from what was wished besides.
    """
    ranked = sorted(found, key=lambda one: (round(abs(one.get("error_percent", 0)), 1), one.get("_far", 0)))
    best: List[Dict[str, Any]] = []
    for one in ranked:
        shown = {key: value for key, value in one.items() if key != "_far"}
        if shown not in best:
            best.append(shown)
    return best[:_SHOWN]


def _answer(inputs: _Inputs, formula: str, results: List[Dict[str, Any]], *notes: str, **more: Any) -> Dict[str, Any]:
    answer: Dict[str, Any] = {"kind": inputs.kind, "formula": formula, **more, "results": results}
    if inputs.assumed:
        answer["assumed"] = inputs.assumed
    if said := [note for note in notes if note]:
        answer["notes"] = said
    return answer


# --------------------------------------------------------------- divider


def _divider(inputs: _Inputs) -> Dict[str, Any]:
    vref, vout = inputs.amount("vref", "V"), inputs.amount("vout", "V")
    vin, ratio, load = inputs.amount("vin", "V"), inputs.amount("ratio", ""), inputs.amount("load", "Ω")
    top, bottom = inputs.amount("r_top", "Ω"), inputs.amount("r_bottom", "Ω")
    feedback = vref is not None
    if feedback:
        if vin is not None or ratio is not None or load is not None:
            raise KiCadError("With vref this is the feedback of a regulator: give vout, without vin, ratio and load.")
        source = vout  # the divider hangs on the output
        ratio = vref / vout if vout else None
    else:
        source = vin
        if ratio is None and vin and vout:
            ratio = vout / vin
        elif ratio is not None and vin:
            vout = ratio * vin
    if ratio is None and not (top and bottom and (vin or feedback)):
        raise KiCadError(
            "divider needs vin and vout, or ratio (vout / vin), or for the feedback of a regulator vout and vref."
        )
    if ratio is not None and not 0 < ratio < 1:
        raise KiCadError("A divider only makes a voltage smaller. " + (
            "vout has to be above vref." if feedback else "vout has to be below vin."
        ))

    def loaded(r: float) -> float:
        return r * load / (r + load) if load else r

    pairs: List[Tuple[float, float]]
    series = "E96"
    if top and bottom:
        pairs, wish = [(top, bottom)], None
        t = inputs.percent("tolerance", 1.0)
    else:
        series = inputs.series("E96")
        t = inputs.tolerance(series)
        pairs, wish = _divider_pairs(inputs, ratio, source, load, top, bottom, series)

    vref_t, vin_t = inputs.percent("vref_tolerance"), inputs.percent("vin_tolerance")

    highest: Dict[str, float] = {}

    def result(r1: float, r2: float) -> Dict[str, Any]:
        lower = loaded(r2)
        if feedback:
            value = vref * (1 + r1 / r2)
            corner = _corners(lambda v, a, b: v * (1 + a / b), (vref, vref_t), (r1, t), (r2, t))
            shown = f"{_shown(vref, 'V')} × (1 + {_ohms(r1)} / {_ohms(r2)}) = {_shown(value, 'V')}"
            wanted, unit, across = vout, "V", value
        else:
            supply, unit = (vin, "V") if vin else (1.0, "")
            value = supply * lower / (r1 + lower)
            corner = _corners(lambda v, a, b: v * loaded(b) / (a + loaded(b)), (supply, vin_t), (r1, t), (r2, t))
            low = f"({_ohms(r2)} ∥ {_ohms(load)})" if load else _ohms(r2)
            shown = f"{_shown(supply, unit)} × {low} / ({_ohms(r1)} + {low}) = {_shown(value, unit)}"
            wanted, across = (vout if vin else ratio), vin
        found = {
            "r_top": _ohms(r1), "r_bottom": _ohms(r2), "vout" if unit else "ratio": _shown(value, unit),
            **_off(value, wanted), "worst_case": _span(corner, unit), "calculation": shown,
        }
        if across:
            current = across / (r1 + lower)
            found["current"] = format_value(current, "A")
            found["power_r_top"] = format_value(current ** 2 * r1, "W")
        if wish:
            found["_far"] = abs(math.log((r1 + r2) / wish))
        highest[shown] = corner[1]
        return found

    lower = "(R_bottom ∥ R_load)" if load else "R_bottom"
    formula = "Vout = Vref × (1 + R_top / R_bottom)" if feedback else f"Vout = Vin × {lower} / (R_top + {lower})"

    def not_above() -> str:
        """Say when the best can give more than was asked for, which is often the most that a pin takes."""
        most = highest[best[0]["calculation"]]
        if feedback or not (vin and vout) or most <= vout:
            return ""
        said = f"The first of these can give up to {_shown(most, 'V')}, more than {_shown(vout, 'V')}."
        if top:
            return said
        least = {r2: loaded(r2 * (1 + t)) * (vin * (1 + vin_t) / vout - 1) / (1 - t) for _, r2 in pairs}
        safe = _best(result(_between(r1, 2 * r1, series)[0], r2) for r2, r1 in least.items())[0]
        return (
            f"{said} If that is a limit, as at the input of an ADC, take r_top {safe['r_top']} and r_bottom "
            f"{safe['r_bottom']}: they give {safe['vout']}, and {safe['worst_case']} in the worst case."
        )

    best = _best(result(*pair) for pair in pairs)
    return _answer(
        inputs, formula, best, not_above(),
        "Here vref is between the feedback pin and ground. For an LM317, LM1117 or AMS1117-ADJ this is wrong: their "
        "reference is between the output and ADJ. Use the kind lm317 for them." if feedback else "",
        "The current into the feedback pin is not included." if feedback else
        "" if load else
        "This is without a load. Whatever draws current from the middle lowers the voltage; give it as load.",
        "" if not feedback or inputs.has("vref_tolerance") else
        "The worst case only covers the resistors. Give vref_tolerance from the datasheet to include the regulator.",
    )


def _lm317(inputs: _Inputs) -> Dict[str, Any]:
    """The two resistors of a regulator that holds its reference between its output and ADJ."""
    vout, bottom = inputs.amount("vout", "V"), inputs.amount("r_bottom", "Ω")
    if vout is None and bottom is None:
        raise KiCadError("lm317 needs vout, the voltage to reach, or r_bottom (ADJ to ground) to get the voltage.")

    def usual(name: str, unit: str, value: float) -> float:
        if (given := inputs.amount(name, unit)) is not None:
            return given
        inputs.assumed.append(f"{name.replace('_', ' ')}: {format_value(value, unit)}, usual for an LM317")
        return value

    vref, adjust = usual("vref", "V", 1.25), usual("adjust_current", "A", 50e-6)
    top = usual("r_top", "Ω", 240)
    if vout is not None and vout <= vref:
        raise KiCadError(f"vout has to be above vref ({_shown(vref, 'V')}); this regulator cannot go lower.")
    if bottom:
        values, t = [bottom], inputs.percent("tolerance", 1.0)
    else:
        series = inputs.series("E96")
        t = inputs.tolerance(series)
        values = nearest((vout - vref) / (vref / top + adjust), series, 3)
    vref_t = inputs.percent("vref_tolerance")

    def output(v: float, r1: float, r2: float) -> float:
        return v * (1 + r2 / r1) + adjust * r2

    results = []
    for r2 in values:
        value = output(vref, top, r2)
        results.append({
            "r_top": _ohms(top), "r_bottom": _ohms(r2), "vout": _shown(value, "V"), **_off(value, vout),
            "worst_case": _span(_corners(output, (vref, vref_t), (top, t), (r2, t)), "V"),
            "current": format_value(vref / top, "A"),
            "calculation": f"{_shown(vref, 'V')} × (1 + {_ohms(r2)} / {_ohms(top)}) + {format_value(adjust, 'A')} × {_ohms(r2)} = {_shown(value, 'V')}",
        })
    return _answer(
        inputs, "Vout = Vref × (1 + R_bottom / R_top) + I_ADJ × R_bottom", _best(results),
        "r_top goes from the output to ADJ, r_bottom from ADJ to ground. Take vref and the current of ADJ from the datasheet.",
        "The current through r_top is the smallest load that is always there. An LM317 can need up to 10mA to hold its voltage.",
        "" if inputs.has("vref_tolerance") else
        "The worst case only covers the resistors. Give vref_tolerance from the datasheet to include the regulator.",
    )


def _divider_pairs(
    inputs: _Inputs, ratio: float, source: Optional[float], load: Optional[float], top: Optional[float],
    bottom: Optional[float], series: str,
) -> Tuple[List[Tuple[float, float]], Optional[float]]:
    """Return the resistors worth a look, and the sum that was wished."""
    def upper(r2: float) -> float:
        lower = r2 * load / (r2 + load) if load else r2
        return lower * (1 / ratio - 1)

    if bottom:
        return [(r1, bottom) for r1 in nearest(upper(bottom), series, 3)], None
    if top:
        lower = top * ratio / (1 - ratio)
        if load:
            if lower >= load:
                raise KiCadError("The load alone pulls the voltage below vout. Use a smaller r_top or a buffer.")
            lower = lower * load / (load - lower)
        return [(top, r2) for r2 in nearest(lower, series, 3)], None
    total, current = inputs.amount("total", "Ω"), inputs.amount("current", "A")
    if total is None:
        if current is None or source is None:
            raise KiCadError(
                "divider needs to know how large the resistors may be: give total (both together), the current through "
                "them (with vin or vout), or one of r_top and r_bottom. A regulator's datasheet often names r_bottom."
            )
        total = source / current
    aim = total * ratio
    return [
        (r1, r2) for r2 in _between(aim / 1.4, aim * 1.4, series) for r1 in nearest(upper(r2), series, 2)
    ], total


# --------------------------------------------------------------- filters


def _attenuation(inputs: _Inputs, edge: float, slope: int) -> Dict[str, str]:
    at = inputs.amount("at", "Hz")
    if at is None:
        return {}
    low = 10 * math.log10(1 + (at / edge) ** slope)
    high = 10 * math.log10(1 + (edge / at) ** slope)
    return {"low_pass_at_that_frequency": f"-{low:.1f} dB", "high_pass_at_that_frequency": f"-{high:.1f} dB"}


def _rc_filter(inputs: _Inputs) -> Dict[str, Any]:
    r, c, wanted = inputs.amount("r", "Ω"), inputs.amount("c", "F"), inputs.amount("frequency", "Hz")
    if wanted is None and not (r and c):
        raise KiCadError("rc_filter needs frequency (where the signal is down by 3 dB), or both r and c.")
    r_series, c_series, note = "E96", "E12", ""
    if r and c:
        pairs = [(r, c)]
    else:
        product = 1 / (2 * math.pi * wanted)
        if r:
            c_series = inputs.series("E12", "c_series")
            pairs = [(r, near) for near in nearest(product / r, c_series, 3)]
        else:
            r_series = inputs.series("E96")
            if c:
                capacitors = [c]
            else:
                c_series = inputs.series("E12", "c_series")
                capacitors = _between(max(product / 100e3, 1e-12), max(product / 1e3, 2e-12), c_series)
                note = "Resistors near 10kΩ come first when they fit as well. Give r or c to fix one of them."
            pairs = [(near, one) for one in capacitors for near in nearest(product / one, r_series, 1)]
    r_t = inputs.percent("tolerance", _TOLERANCE[r_series])
    c_t = inputs.percent("c_tolerance", _TOLERANCE[c_series])

    def edge(r: float, c: float) -> float:
        return 1 / (2 * math.pi * r * c)

    results = [{
        "r": _ohms(r), "c": format_value(c, "F"), "frequency": _shown(edge(r, c), "Hz"),
        **_off(edge(r, c), wanted), "worst_case": _span(_corners(edge, (r, r_t), (c, c_t)), "Hz"),
        "time_constant": format_value(r * c, "s"), **_attenuation(inputs, edge(r, c), 2),
        "calculation": f"1 / (2π × {_ohms(r)} × {format_value(c, 'F')}) = {_shown(edge(r, c), 'Hz')}",
        "_far": abs(math.log(r / 10e3)),
    } for r, c in pairs]
    return _answer(
        inputs, "f = 1 / (2π × R × C)", _best(results), note,
        "This is without what is connected: the source adds to R, and the load is parallel to C or R.",
    )


def _lc_filter(inputs: _Inputs) -> Dict[str, Any]:
    l, c, wanted = inputs.amount("l", "H"), inputs.amount("c", "F"), inputs.amount("frequency", "Hz")
    impedance = inputs.amount("impedance", "Ω")
    if not (l and c) and (wanted is None or not (l or c or impedance)):
        raise KiCadError("lc_filter needs frequency and one of l, c and impedance (√(L / C)), or both l and c.")
    l_series, c_series = "E12", "E12"
    if l and c:
        pairs = [(l, c)]
    else:
        product = 1 / (2 * math.pi * wanted) ** 2
        l_series, c_series = inputs.series("E12"), inputs.series("E12", "c_series")
        if l:
            pairs = [(l, near) for near in nearest(product / l, c_series, 3)]
        elif c:
            pairs = [(near, c) for near in nearest(product / c, l_series, 3)]
        else:
            aim = impedance / (2 * math.pi * wanted)
            pairs = [(one, nearest(product / one, c_series)[0]) for one in _between(aim / 2, aim * 2, l_series)]
    l_t = inputs.percent("tolerance", 20.0, ", usual for inductors")
    c_t = inputs.percent("c_tolerance", _TOLERANCE[c_series])

    def edge(l: float, c: float) -> float:
        return 1 / (2 * math.pi * math.sqrt(l * c))

    results = [{
        "l": format_value(l, "H"), "c": format_value(c, "F"), "frequency": _shown(edge(l, c), "Hz"),
        **_off(edge(l, c), wanted), "worst_case": _span(_corners(edge, (l, l_t), (c, c_t)), "Hz"),
        "impedance": _ohms(math.sqrt(l / c)),
        "calculation":
            f"1 / (2π × √({format_value(l, 'H')} × {format_value(c, 'F')})) = {_shown(edge(l, c), 'Hz')}",
        "_far": abs(math.log(math.sqrt(l / c) / impedance)) if impedance else 0,
    } for l, c in pairs]
    return _answer(
        inputs, "f = 1 / (2π × √(L × C))", _best(results),
        "At this frequency the filter can make a signal larger instead of smaller. How much depends on the resistance "
        "around it.",
        "The capacitance of ceramic capacitors drops with the voltage on them. The datasheet shows how far.",
    )


# ----------------------------------------------------------- single parts


def _led_resistor(inputs: _Inputs) -> Dict[str, Any]:
    supply = inputs.amount("supply", "V", "the voltage that feeds the LED")
    forward = inputs.amount("vf", "V", "the forward voltage from the LED's datasheet, at the wanted current")
    wanted = inputs.amount("current", "A") if inputs.has("resistance") else inputs.amount(
        "current", "A", "the current through the LED",
    )
    given = inputs.amount("resistance", "Ω")
    count = int(inputs.number("leds", 1)) if inputs.has("leds") else 1
    if count < 1:
        raise KiCadError("leds is the number of LEDs in a row, at least 1.")
    left = supply - count * forward
    if left <= 0:
        raise KiCadError(
            f"{_shown(count * forward, 'V')} for the LED is not below the supply of {_shown(supply, 'V')}. "
            "It needs a higher voltage or an LED driver."
        )
    if given:
        values, t = [given], inputs.percent("tolerance", 1.0)
    else:
        series = inputs.series("E96")
        t = inputs.tolerance(series)
        values = nearest(left / wanted, series, 3)
    lowest, highest = inputs.amount("vf_min", "V") or forward, inputs.amount("vf_max", "V") or forward

    drop = _shown(forward, "V") if count == 1 else f"{count} × {_shown(forward, 'V')}"
    results = []
    for r in values:
        current = left / r
        corner = (max(supply - count * highest, 0) / (r * (1 + t)), (supply - count * lowest) / (r * (1 - t)))
        results.append({
            "resistance": _ohms(r), "current": _shown(current, "A"), **_off(current, wanted),
            "worst_case": _span(corner, "A"), "power_in_resistor": format_value(current ** 2 * r, "W"),
            "worst_case_power": format_value(corner[1] ** 2 * r * (1 - t), "W"),
            "calculation": f"({_shown(supply, 'V')} - {drop}) / {_ohms(r)} = {_shown(current, 'A')}",
        })
    return _answer(
        inputs, "I = (V_supply - V_LED) / R, power in the resistor = I² × R", _best(results),
        "" if inputs.has("vf_min") or inputs.has("vf_max") else
        "The worst case only covers the resistor. Give vf_min and vf_max from the datasheet to include the LED.",
        "A pin that switches the LED has a voltage of its own; subtract it from the supply." if supply <= 5.5 else "",
    )


#: NXP UM10204: highest rise time, current a device must be able to sink, highest capacitance of the bus.
_I2C = {
    "standard": (100e3, 1000e-9, 3e-3, 400e-12), "fast": (400e3, 300e-9, 3e-3, 400e-12),
    "fast_plus": (1e6, 120e-9, 20e-3, 550e-12),
}


def _pull_up(inputs: _Inputs) -> Dict[str, Any]:
    voltage = inputs.amount("voltage", "V", "the supply of the pull-ups")
    capacitance = inputs.amount(
        "capacitance", "F",
        "what hangs on one line: the pins of all devices (their datasheets, at most 10pF each) and the wiring",
    )
    text = str(inputs.given.get("speed", "")).strip().lower().replace("-", "_").replace(" ", "_").removesuffix("_mode")
    text = {"fast+": "fast_plus", "fast_mode_plus": "fast_plus", "fm+": "fast_plus"}.get(text, text)
    if text not in _I2C:
        clock = inputs.amount("speed", "Hz", "100kHz, 400kHz or 1MHz")
        text = next((name for name, limits in _I2C.items() if clock <= limits[0]), "")
        if not text:
            raise KiCadError("Above 1MHz I²C needs a current source instead of a resistor alone.")
    _, rise, sink, most = _I2C[text]
    low = 0.4
    if voltage <= 2.0:  # another line of the specification
        low, sink = 0.2 * voltage, 2e-3
    rise = inputs.amount("rise_time", "s") or rise
    sink = inputs.amount("sink_current", "A") or sink
    low = inputs.amount("low_voltage", "V") or low
    if low >= voltage:
        raise KiCadError("low_voltage has to be below voltage.")
    factor = math.log(0.7 / 0.3)
    smallest, largest = (voltage - low) / sink, rise / (factor * capacitance)

    def result(r: float, t: float) -> Dict[str, Any]:
        rises = format_value(factor * r * capacitance, "s")
        return {
            "resistance": _ohms(r), "rise_time": rises,
            "worst_case": _span(_corners(lambda one: factor * one * capacitance, (r, t)), "s"),
            "current_when_low": format_value((voltage - low) / r, "A"),
            "fits": r * (1 - t) >= smallest * 0.9999 and r * (1 + t) <= largest * 1.0001,
            "calculation": f"{factor:.4f} × {_ohms(r)} × {format_value(capacitance, 'F')} = {rises}",
        }

    given = inputs.amount("resistance", "Ω")
    notes = [
        f"Limits of {text.replace('_', ' ')} mode from the I²C specification (NXP UM10204).",
        "Several pull-ups on one line count together, as resistors in parallel.",
    ]
    if capacitance > most:
        notes.append(f"The specification allows at most {format_value(most, 'F')} on a line in this mode.")
    if given:
        results = [result(given, inputs.percent("tolerance", 1.0))]
    elif smallest > largest:
        results = []
        notes.append("No resistor fits: use less capacitance, a lower speed, or devices that can sink more current.")
    else:
        # The exact value hardly matters, so ordinary ones are shown.
        series = inputs.series("E12")
        t = inputs.percent("tolerance", 1.0)
        fitting = [r for r in _between(smallest, largest, series) if r * (1 - t) >= smallest and r * (1 + t) <= largest]
        step = max((len(fitting) - 1) / (_SHOWN - 1), 1)
        results = [result(fitting[round(n * step)], t) for n in range(min(_SHOWN, len(fitting)))]
        if fitting:
            notes.append("A small value makes the edges steep, a large one saves current.")
        else:
            notes.append(f"No value of {series} lies in this range. Try a finer series.")
    return _answer(
        inputs, "R_min = (V - V_low) / I_sink, R_max = t_rise / (0.8473 × C)", results, *notes,
        range={
            "min": _ohms(smallest), "max": _ohms(largest),
            "calculation":
                f"({_shown(voltage, 'V')} - {_shown(low, 'V')}) / {format_value(sink, 'A')} = {_ohms(smallest)}; "
                f"{_shown(rise, 's')} / ({factor:.4f} × {format_value(capacitance, 'F')}) = {_ohms(largest)}",
        },
    )


def _crystal_load(inputs: _Inputs) -> Dict[str, Any]:
    wanted = inputs.amount("load", "F", "the load capacitance from the crystal's datasheet")
    stray = inputs.amount(
        "stray", "F",
        "what the pins of the chip and the tracks add between the two sides of the crystal (the chip's datasheet)",
    )
    given = inputs.amount("c", "F")
    if stray >= wanted:
        raise KiCadError("stray alone is already as large as the load. Look for a crystal with a larger load.")
    if given:
        values, t = [given], inputs.percent("tolerance", 5.0)
    else:
        series = inputs.series("E12")
        values, t = nearest(2 * (wanted - stray), series, 3), inputs.percent("tolerance", 5.0)

    def seen(c1: float, c2: float) -> float:
        return c1 * c2 / (c1 + c2) + stray

    results = [{
        "c": f"2 × {format_value(c, 'F')}", "load": format_value(seen(c, c), "F"), **_off(seen(c, c), wanted),
        "worst_case": _span(_corners(seen, (c, t), (c, t)), "F"),
        "calculation": f"{format_value(c, 'F')} / 2 + {format_value(stray, 'F')} = {format_value(seen(c, c), 'F')}",
    } for c in values]
    return _answer(
        inputs, "C_load = C1 × C2 / (C1 + C2) + C_stray, with two equal capacitors C = 2 × (C_load - C_stray)",
        _best(results),
        "Use C0G (NP0) capacitors; others change with temperature and voltage.",
    )


# ---------------------------------------------------------- combinations


def _unit_of(text: Any) -> str:
    """Tell a capacitor or an inductor from a resistor."""
    if match := re.search(r"\d\s*[fpnuµμm]?(F|H)\b", str(text)):
        return match[1]
    # Nobody has resistors of some nano or micro ohms: "100n" is a capacitor.
    return "F" if re.match(r"\s*[\d.,]+\s*[pnuµμ]", str(text)) else "Ω"


def _combined(kind: str) -> Callable[[_Inputs], Dict[str, Any]]:
    def calculate_it(inputs: _Inputs) -> Dict[str, Any]:
        together = inputs.given.pop("values", None)
        first = together[0] if isinstance(together, (list, tuple)) and together else inputs.given.get("value", "")
        unit = _unit_of(first)
        # Resistors and inductors in a row add up, and so do capacitors side by side.
        adds = (kind == "series") != (unit == "F")

        def total(*values: float) -> float:
            return sum(values) if adds else 1 / sum(1 / value for value in values)

        def shown(values: Sequence[float]) -> str:
            names = [_shown(value, unit) for value in values]
            left = " + ".join(names) if adds else f"1 / ({' + '.join(f'1/{name}' for name in names)})"
            return f"{left} = {_shown(total(*values), unit)}"

        series = "E12" if unit != "Ω" else "E96"
        if together is not None:
            if not isinstance(together, (list, tuple)) or len(together) < 2:
                raise KiCadError(f"{kind} needs a list of values, like [\"10k\", \"4.7k\"].")
            groups = [[_Inputs(kind, ["value"], {"value": one}).amount("value", unit) for one in together]]
            wanted, t = None, inputs.percent("tolerance", _TOLERANCE[series])
        else:
            wanted = inputs.amount("value", unit, "the value to reach, or values to add up")
            series = inputs.series(series)
            t = inputs.tolerance(series)
            groups = _pairs(kind, wanted, inputs.amount("existing", unit), series, adds)
        results = [{
            "values": [format_value(value, unit) for value in group], "total": _shown(total(*group), unit),
            **_off(total(*group), wanted), "worst_case": _span(_corners(total, *((value, t) for value in group)), unit),
            "calculation": shown(group), "_far": max(group) / min(group),
        } for group in groups]
        single = nearest(wanted, series)[0] if wanted else 0
        note = ""
        if wanted and abs(single / wanted - 1) < 0.001:
            note = f"{format_value(single, unit)} is a single value of {series}."
        return _answer(inputs, "sum of the values" if adds else "1 / total = sum of 1 / value", _best(results), note)

    return calculate_it


def _pairs(kind: str, wanted: float, existing: Optional[float], series: str, adds: bool) -> List[List[float]]:
    def missing(one: float) -> float:
        return wanted - one if adds else 1 / (1 / wanted - 1 / one)

    if existing:
        if existing >= wanted if adds else existing <= wanted:
            limit = "larger, so existing has to be below" if adds else "smaller, so existing has to be above"
            raise KiCadError(f"Two of them in {kind} are always {limit} value.")
        return [[existing, near] for near in nearest(missing(existing), series, 3)]
    # The larger part of a sum, or the smaller of the two that share the work.
    firsts = _between(wanted / 2, wanted * 0.99, series) if adds else _between(wanted * 1.01, wanted * 2, series)
    return [[one, near] for one in firsts for near in nearest(missing(one), series, 2)]


def _nearest(inputs: _Inputs) -> Dict[str, Any]:
    unit = _unit_of(inputs.given.get("value", ""))
    wanted = inputs.amount("value", unit, "the value to look for")
    series = inputs.series("E96" if unit == "Ω" else "E12")
    t = inputs.tolerance(series)
    results = [{
        "value": format_value(value, unit), **_off(value, wanted),
        "worst_case": _span((value * (1 - t), value * (1 + t)), unit),
        "calculation": f"{format_value(value, unit)} / {_shown(wanted, unit)} = {value / wanted:.4f}",
    } for value in nearest(wanted, series, 3)]
    others = [name for name in SERIES if abs(nearest(wanted, name)[0] / wanted - 1) < 1e-6]
    note = f"{_shown(wanted, unit)} itself is a value of {others[0]}." if others and series not in others else ""
    return _answer(inputs, f"values of {series} (IEC 60063)", _best(results), note)


# ---------------------------------------------------------------- tracks


_MILLIMETRES = {
    "mm": 1, "cm": 10, "m": 1000, "um": 1e-3, "µm": 1e-3, "μm": 1e-3, "mil": 0.0254, "in": 25.4,
    "oz": 0.035,  # the weight of copper on a square foot, as board makers give it
}


def _length(inputs: _Inputs, name: str, default: float = 0.0, shown: str = "") -> float:
    """Return a length in millimetres."""
    if not inputs.has(name):
        if default:
            inputs.assumed.append(f"{name}: {shown}")
        return default
    text = str(inputs.given[name]).strip().lower()
    match = re.fullmatch(r"(\d*[.,]?\d+)\s*(mm|cm|m|um|µm|μm|mils?|oz|in)?", text)
    if not match or (value := float(match[1].replace(",", "."))) <= 0:
        raise KiCadError(f"{name} = {text!r} cannot be read. Write it like 0.5mm, 35um or 1oz.")
    return value * _MILLIMETRES[(match[2] or "mm").rstrip("s")]


def _trace_width(inputs: _Inputs) -> Dict[str, Any]:
    width = _length(inputs, "width")
    why = "" if width else "the current through the track, or width to get the current"
    current = inputs.amount("current", "A", why)
    rise = inputs.number("temperature_rise", 10, "°C")
    thickness = _length(inputs, "thickness", 0.035, "35µm (1 oz) of copper")
    layer = str(inputs.given.get("layer", "outer")).lower()
    if not inputs.has("layer"):
        inputs.assumed.append("layer: outer")
    if layer not in ("outer", "inner"):
        raise KiCadError("layer is outer or inner.")
    if rise <= 0:
        raise KiCadError("temperature_rise has to be above 0.")
    k = 0.048 if layer == "outer" else 0.024
    mil = 0.0254

    def carries(width: float) -> float:
        return k * rise ** 0.44 * (width * thickness / mil ** 2) ** 0.725

    needed = width or ((current / (k * rise ** 0.44)) ** (1 / 0.725)) * mil ** 2 / thickness
    allowed = carries(needed)
    area = needed * thickness / mil ** 2
    # Rounded up, so that the width shown really carries the current.
    shown = f"{width:.3g}mm" if width else f"{math.ceil(needed * 1000 - 1e-6) / 1000:g}mm"
    found: Dict[str, Any] = {"width": shown, "current": format_value(allowed, "A")}
    if width and current:
        found["fits"] = allowed >= current
    found["calculation"] = f"{k} × {rise:g}^0.44 × {area:.4g}^0.725 = {format_value(allowed, 'A')}"
    if length := _length(inputs, "length"):
        ambient = inputs.number("ambient", 25, "°C")
        resistance = 1.72e-5 * (1 + 0.00393 * (ambient + rise - 20)) * length / (needed * thickness)
        flowing = current or allowed
        found.update(
            resistance=format_value(resistance, "Ω"), voltage_drop=format_value(resistance * flowing, "V"),
            power=format_value(resistance * flowing ** 2, "W"),
        )
    return _answer(
        inputs, "I = k × ΔT^0.44 × A^0.725 (IPC-2221), A in square mils, k = 0.048 on outer and 0.024 on inner layers",
        [found],
        "This is the curve of IPC-2221 for a single track in still air. It is an estimate: neighbours that get warm "
        "make it worse, copper planes nearby make it better. IPC-2152 is the newer method.",
        "This is the smallest width. Etching takes a little away, so leave some room." if not width else "",
        _outside_of_ipc(allowed, rise, needed),
    )


def _outside_of_ipc(current: float, rise: float, width: float) -> str:
    """Say so when a track is outside of what IPC-2221 was measured for."""
    if current > 35 or rise > 100 or rise < 10 or width > 10.16:
        return "IPC-2221 only covers up to 35A, a rise of 10 to 100°C and tracks up to 10mm (400 mil); this is outside."
    return ""


#: Tracks that a board maker can still make, and that still are tracks, in mm.
_NARROWEST, _WIDEST = 0.05, 8.0


def _impedance(inputs: _Inputs) -> Dict[str, Any]:
    height = _length(inputs, "height")
    if not height:
        raise KiCadError(
            "impedance needs height: the distance from the track to the next plane, from the stackup "
            "(pcb_get_layer_stackup), like 0.21mm."
        )
    width, gap = _length(inputs, "width"), _length(inputs, "gap")
    wanted = inputs.amount("target", "Ω", "" if width else "the impedance to reach, like 90, or width to get the impedance")
    pair = str(inputs.given.get("pair", "")).lower() in ("true", "yes", "1") or bool(gap)
    if pair and not gap and not width:
        raise KiCadError("A pair needs its gap or its width too, for example the smallest gap of the board maker, 0.15mm.")
    if pair and not gap and not wanted:
        raise KiCadError("A pair needs its gap, or target to get the gap.")
    epsilon = inputs.number("epsilon_r", 4.4, ", usual for FR4")
    second = _length(inputs, "second_height")
    beside = _length(inputs, "coplanar_gap")
    if second and beside:
        raise KiCadError("coplanar_gap only works for an outer layer, without second_height.")
    mask = 0.0
    if not second and str(inputs.given.get("mask", "")).strip().lower() not in ("0", "no", "none", "false"):
        mask = _length(inputs, "mask", 0.02, "20µm of solder mask over the tracks")
    shape = CrossSection(
        width=width, height=height, epsilon_r=epsilon, thickness=_length(inputs, "thickness", 0.035, "35µm (1 oz) of copper"),
        gap=gap, second_height=second, coplanar_gap=beside, mask=mask,
    )
    if epsilon < 1:
        raise KiCadError("epsilon_r cannot be below 1.")
    if max(width, gap, height, second, beside) > 50:
        raise KiCadError("The lengths are in mm; more than 50 mm cannot be right.")

    if not width:
        solved = solve_for(shape, wanted, "width", _NARROWEST, _WIDEST)
    elif pair and not gap:
        solved = solve_for(shape, wanted, "gap", _NARROWEST, _WIDEST)
    else:
        solved = shape
    if solved is None:
        name = "width" if not width else "gap"
        raise KiCadError(
            f"No {name} from {_NARROWEST:g} to {_WIDEST:g} mm gives {_ohms(wanted)} at this height. "
            "Change the other lengths, or use a layer that is closer to a plane."
        )
    # Board makers work in steps of 0.001 mm at best.
    solved = CrossSection(**{**solved.__dict__, "width": round(solved.width, 3), "gap": round(solved.gap, 3)})
    line = line_of(solved)
    thinner, thicker = (
        line_of(CrossSection(**{**solved.__dict__, "height": height * by, "second_height": second * by})).impedance
        for by in (0.9, 1.1)
    )
    found: Dict[str, Any] = {"width": f"{solved.width:g}mm"}
    if pair:
        found["gap"] = f"{solved.gap:g}mm"
    found.update({
        "differential_impedance" if pair else "impedance": f"{line.impedance:.1f}Ω",
        **({"error_percent": round(100 * (line.impedance / wanted - 1), 1) + 0.0} if wanted else {}),
        "with_height_10_percent_off": f"{thinner:.1f}Ω to {thicker:.1f}Ω",
        "epsilon_effective": round(line.epsilon_effective, 2), "delay": f"{line.delay:.2f}ps/mm",
    })
    return _answer(
        inputs, "field calculation over the cross section (method of moments), Z = 1 / (c × √(C × C_air))", [found],
        "It is within about 2% of a field solver for these numbers. The calculator of the board maker knows the real "
        "stackup; compare with it when the board is made with controlled impedance.",
        "Without second_height the track is on an outer layer. Ground on the same layer closer than about twice the "
        "height lowers the impedance; give its distance as coplanar_gap." if not second and not beside else "",
        "The plane has to be there without a gap along the whole track, or this number means nothing.",
        "Tracks or gaps below 0.1mm cost extra at most board makers, or cannot be made."
        if min(solved.width, solved.gap or 1, beside or 1) < 0.1 else "",
    )


# ---------------------------------------------------------------- supplies


def _heat(inputs: _Inputs) -> Dict[str, Any]:
    power = inputs.amount("power", "W")
    current = None if power else inputs.amount(
        "current", "A", "the current it delivers, with vin and vout; or power, what it turns into heat",
    )
    if power is None:
        vin, vout = inputs.amount("vin", "V", "the voltage in"), inputs.amount("vout", "V", "the voltage out")
        if efficiency := inputs.percent("efficiency"):
            each = vout * (1 / efficiency - 1)
            formula = f"{_shown(vout, 'V')} × {_shown(current, 'A')} × (1 / {efficiency:g} - 1)"
        elif vin > vout:
            each = vin - vout
            formula = f"({_shown(vin, 'V')} - {_shown(vout, 'V')}) × {_shown(current, 'A')}"
        else:
            raise KiCadError("vin has to be above vout for a linear regulator. For a switching one give efficiency, in percent.")
        power = each * current
        own = inputs.amount("quiescent", "A")
        if own:
            power += vin * own
            formula += f" + {_shown(vin, 'V')} × {_shown(own, 'A')}"
        formula += f" = {format_value(power, 'W')}"
    else:
        each, formula = 0.0, f"P = {format_value(power, 'W')}"
    ambient, limit = inputs.number("ambient", 40, "°C"), inputs.number("limit", 125, "°C, the usual highest for the chip")
    if limit <= ambient:
        raise KiCadError("limit, the highest temperature of the chip, has to be above ambient.")
    found: Dict[str, Any] = {"power": format_value(power, "W"), "theta_needed": f"below {(limit - ambient) / power:.3g}°C/W"}
    if inputs.has("theta"):
        theta = inputs.number("theta", 0)
        chip = ambient + power * theta
        found.update({
            "chip_temperature": f"{chip:.0f}°C", "fits": chip <= limit, "highest_power": format_value((limit - ambient) / theta, "W"),
        })
        if each:
            found["highest_current"] = format_value((limit - ambient) / theta / each, "A")
        formula += f"; {ambient:g}°C + {format_value(power, 'W')} × {theta:g}°C/W = {chip:.0f}°C"
    found["calculation"] = formula
    return _answer(
        inputs, "T_chip = T_ambient + P × θJA", [found],
        "θJA in a datasheet is for a test board with a lot of copper. On a small board it is often half as much again "
        "or more, so stay well below the limit.",
        "" if inputs.has("theta") else "Give theta, θJA from the datasheet of the part in its package, to get the temperature.",
    )


def _switcher(boost: bool) -> Callable[[_Inputs], Dict[str, Any]]:
    def calculate_it(inputs: _Inputs) -> Dict[str, Any]:
        vin = inputs.amount("vin", "V", "the lowest voltage in" if boost else "the highest voltage in")
        vout = inputs.amount("vout", "V", "the voltage out")
        current = inputs.amount("current", "A", "the highest current out")
        frequency = inputs.amount("frequency", "Hz", "the switching frequency from the datasheet, like 500kHz")
        if (vin >= vout) if boost else (vin <= vout):
            raise KiCadError(f"vin has to be {'below' if boost else 'above'} vout for a {inputs.kind} converter.")
        if boost:
            efficiency = inputs.percent("efficiency", 90.0)
            duty, through = 1 - vin * efficiency / vout, vout * current / (vin * efficiency)
            rise = vin * duty / frequency  # volts times seconds on the inductor in each cycle
        else:
            duty, through = vout / vin, current
            rise = vout * (1 - duty) / frequency
        if given := inputs.amount("inductance", "H"):
            values = [given]
        else:
            ripple = inputs.percent("ripple", 30.0, " of the current in the inductor")
            values = nearest(rise / (ripple * through), inputs.series("E6"), 3)
        allowed = inputs.amount("output_ripple", "V")
        if not allowed:
            allowed = vout / 100
            inputs.assumed.append(f"output ripple: {format_value(allowed, 'V')}, 1% of vout")
        results = []
        for inductance in sorted(values):
            swing = rise / inductance
            least = current * duty / (frequency * allowed) if boost else swing / (8 * frequency * allowed)
            entry = {
                "inductance": _shown(inductance, "H"), "ripple_current": format_value(swing, "A"),
                "ripple_percent": round(100 * swing / through), "peak_current": format_value(through + swing / 2, "A"),
                "least_output_capacitance": format_value(least, "F"),
                "highest_esr": _ohms(allowed / (through + swing / 2 if boost else swing)),
                "calculation": (
                    f"{_shown(vin, 'V')} × {duty:.3g}" if boost else f"{_shown(vout, 'V')} × (1 - {duty:.3g})"
                ) + f" / ({format_value(frequency, 'Hz')} × {_shown(inductance, 'H')}) = {format_value(swing, 'A')}",
            }
            if swing > 2 * through:
                entry["note"] = "The current falls to zero in each cycle, so these numbers are not right for it."
            results.append(entry)
        facts = {"duty_percent": round(100 * duty, 1), "on_time": format_value(duty / frequency, "s")}
        if boost:
            facts["input_current"] = format_value(through, "A")
        else:
            facts["input_capacitor_rms_current"] = format_value(current * math.sqrt(duty * (1 - duty)), "A")
        return _answer(
            inputs, "ΔI = V_in × D / (f × L), C = I_out × D / (f × ΔV), D = 1 - V_in × η / V_out" if boost else
            "ΔI = V_out × (1 - D) / (f × L), C = ΔI / (8 × f × ΔV), D = V_out / V_in", results,
            "What the datasheet of the regulator recommends comes first: its control loop only works with some inductors and capacitors.",
            "The saturation current of the inductor has to be above peak_current with 20% to spare"
            + (", and the current limit of the switch above peak_current." if boost else "."),
            "A ceramic capacitor loses half or more of its value near its rated voltage, so take several times the least capacitance.",
            "" if boost else "Compare on_time with the minimum on-time of the regulator.", **facts,
        )

    return calculate_it


# ------------------------------------------------------------------ kinds

#: The function and the inputs of each kind.
KINDS: Dict[str, Tuple[Callable[[_Inputs], Dict[str, Any]], Tuple[str, ...]]] = {
    "divider": (_divider, (
        "vin", "vout", "ratio", "vref", "total", "current", "r_top", "r_bottom", "load", "series", "tolerance",
        "vref_tolerance", "vin_tolerance",
    )),
    "lm317": (_lm317, (
        "vout", "r_top", "r_bottom", "vref", "adjust_current", "series", "tolerance", "vref_tolerance",
    )),
    "rc_filter": (_rc_filter, ("frequency", "r", "c", "at", "series", "c_series", "tolerance", "c_tolerance")),
    "lc_filter": (_lc_filter, ("frequency", "l", "c", "impedance", "series", "c_series", "tolerance", "c_tolerance")),
    "led_resistor": (_led_resistor, (
        "supply", "vf", "current", "resistance", "leds", "vf_min", "vf_max", "series", "tolerance",
    )),
    "pull_up": (_pull_up, (
        "voltage", "speed", "capacitance", "resistance", "rise_time", "sink_current", "low_voltage", "series",
        "tolerance",
    )),
    "crystal_load": (_crystal_load, ("load", "stray", "c", "series", "tolerance")),
    "parallel": (_combined("parallel"), ("value", "existing", "values", "series", "tolerance")),
    "series": (_combined("series"), ("value", "existing", "values", "series", "tolerance")),
    "nearest": (_nearest, ("value", "series", "tolerance")),
    "trace_width": (_trace_width, (
        "current", "width", "temperature_rise", "thickness", "layer", "length", "ambient",
    )),
    "impedance": (_impedance, (
        "height", "target", "width", "gap", "pair", "epsilon_r", "thickness", "coplanar_gap", "second_height", "mask",
    )),
    "heat": (_heat, ("vin", "vout", "current", "power", "efficiency", "quiescent", "theta", "ambient", "limit")),
    "buck": (_switcher(boost=False), (
        "vin", "vout", "current", "frequency", "inductance", "ripple", "output_ripple", "series",
    )),
    "boost": (_switcher(boost=True), (
        "vin", "vout", "current", "frequency", "efficiency", "inductance", "ripple", "output_ripple", "series",
    )),
}


def calculate(kind: str, **inputs: Any) -> Dict[str, Any]:
    """Return values for a standard circuit, see :data:`KINDS`.

    Values are texts as people write them (``"4k7"``, ``"100nF"``, ``"3.3V"``)
    or numbers in base units.  Tolerances are in percent.

    Returns:
        ``results`` has the best few combinations with ``error_percent``,
        ``worst_case`` over the tolerances and the ``calculation``;
        ``assumed`` lists what was not given.

    Raises:
        KiCadError: An input is missing or cannot be right; the text says which.
    """
    if kind not in KINDS:
        raise KiCadError(f"There is no calculation {kind!r}. There are {', '.join(KINDS)}.")
    function, names = KINDS[kind]
    return function(_Inputs(kind, names, inputs))
