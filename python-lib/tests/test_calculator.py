"""Tests for the standard values in ``kicad/calculator.py``."""

import math
import re

import pytest

from kiassist_utils.kicad.calculator import KINDS, SERIES, calculate, nearest
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad.values import parse_value


def number(text):
    """Read a result back, the first number of a range."""
    return parse_value(text.split(" to ")[0])


def ends(text):
    return [parse_value(part) for part in text.split(" to ")]


# ---------------------------------------------------------------- series


def test_series_are_those_of_the_standard():
    assert {name: len(steps) for name, steps in SERIES.items()} == {
        "E6": 6, "E12": 12, "E24": 24, "E48": 48, "E96": 96, "E192": 192,
    }
    assert SERIES["E6"] == (1.0, 1.5, 2.2, 3.3, 4.7, 6.8)
    assert SERIES["E12"] == (1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2)
    for step in (1.02, 1.33, 2.49, 4.99, 6.49, 9.76):
        assert step in SERIES["E96"]
    # The rounded power of ten would be 9.19.
    assert 9.2 in SERIES["E192"] and 9.19 not in SERIES["E192"]


@pytest.mark.parametrize("value, series, best", [
    (4700, "E24", 4700), (4700, "E96", 4750), (9.9, "E12", 10), (0.099, "E6", 0.1), (995e3, "E96", 1e6),
    (1e-7, "E12", 1e-7),
])
def test_nearest_looks_into_the_next_decade(value, series, best):
    assert nearest(value, series)[0] == pytest.approx(best)


def test_nearest_names_the_error_and_the_series_that_has_the_value():
    answer = calculate("nearest", value="4.7k")
    assert answer["results"][0] == {
        "value": "4.75kΩ", "error_percent": 1.06, "worst_case": "4.702kΩ to 4.798kΩ",
        "calculation": "4.75kΩ / 4.7kΩ = 1.0106",
    }
    assert answer["notes"] == ["4.7kΩ itself is a value of E6."]
    assert "tolerance: 1%, usual for E96" in answer["assumed"]
    # A capacitor is known by its unit or its size, and comes in E12.
    assert [calculate("nearest", value=text)["results"][0]["value"] for text in ("0.1uF", "100n", "9uH")] == [
        "100nF", "100nF", "8.2µH",
    ]


# --------------------------------------------------------------- divider


def test_divider():
    answer = calculate("divider", vin="12V", vout="3.3V", total="100k")
    assert answer["formula"] == "Vout = Vin × R_bottom / (R_top + R_bottom)" and len(answer["results"]) == 5
    for one in answer["results"]:
        top, bottom = number(one["r_top"]), number(one["r_bottom"])
        assert 12 * bottom / (top + bottom) == pytest.approx(number(one["vout"]), rel=1e-3)
        assert abs(one["error_percent"]) < 1 and 60e3 < top + bottom < 150e3
        low, high = ends(one["worst_case"])
        assert low < number(one["vout"]) < high
        assert low == pytest.approx(12 * bottom * 0.99 / (top * 1.01 + bottom * 0.99), rel=1e-3)
        assert f"12V × {one['r_bottom']} / ({one['r_top']} + {one['r_bottom']})" in one["calculation"]


def test_divider_with_a_load():
    free = calculate("divider", vin=5, vout=2.5, r_top="1k")["results"][0]
    loaded = calculate("divider", vin=5, vout=2.5, r_top="1k", load="10k")["results"][0]
    assert free["r_bottom"] == "1kΩ" and loaded["r_bottom"] == "1.1kΩ"
    given = calculate("divider", vin=5, r_top="1k", r_bottom="1k", load="1k")["results"][0]
    assert given["vout"] == "1.667V" and "error_percent" not in given
    with pytest.raises(KiCadError, match="load alone"):
        calculate("divider", vin=5, vout=3.3, r_top="10k", load="1k")


@pytest.mark.parametrize("more", [{}, {"series": "E24", "tolerance": 5}, {"series": "E12"}, {"vin_tolerance": 5}, {"load": "1M"}])
@pytest.mark.parametrize("vin", [5, 12, 48])
@pytest.mark.parametrize("vout", [0.6, 1.1, 2.5, 3.3, 4.096])
def test_a_divider_for_a_pin_that_takes_no_more(vin, vout, more):
    """The nearest values are above the limit as often as below."""
    answer = calculate("divider", vin=vin, vout=vout, current="100uA", **more)
    highest = ends(answer["results"][0]["worst_case"])[1]
    advised = re.search(r"take r_top (\S+) and r_bottom (\S+): they give (\S+),", answer["notes"][0])
    assert bool(advised) == (highest > vout)
    if advised:
        more = {name: value for name, value in more.items() if name != "series"} | {"tolerance": more.get("tolerance", 1 if "series" not in more else 10)}
        given = calculate("divider", vin=vin, r_top=advised[1], r_bottom=advised[2], **more)["results"][0]
        assert given["vout"] == advised[3] and ends(given["worst_case"])[1] <= vout * 1.0005  # as it is shown


def test_a_limit_is_only_named_where_there_can_be_one():
    assert not any("limit" in note for note in calculate("divider", vref=0.8, vout=3.3, r_bottom="10k")["notes"])
    assert not any("more than" in note for note in calculate("divider", vin=12, r_top="10k", r_bottom="1k")["notes"])
    note = calculate("divider", vin=12, vout=3.3, r_top="10k")["notes"][0]
    assert "more than 3.3V." in note and "take" not in note


def test_feedback_of_a_regulator():
    answer = calculate("divider", vref="0.8V", vout="3.3V", r_bottom="10k", vref_tolerance=2)
    best = answer["results"][0]
    assert (best["r_top"], best["vout"], best["error_percent"]) == ("31.6kΩ", "3.328V", 0.85)
    assert best["calculation"] == "800mV × (1 + 31.6kΩ / 10kΩ) = 3.328V"
    # Low reference, small top and large bottom resistor.
    assert ends(best["worst_case"])[0] == pytest.approx(0.784 * (1 + 31.284 / 10.1), rel=1e-3)
    assert any("vref_tolerance" in note for note in calculate("divider", vref=0.8, vout=3.3, r_bottom="10k")["notes"])


def test_ratio_and_current():
    best = calculate("divider", ratio=0.5, total="20k", series="E24")["results"][0]
    assert (best["r_top"], best["r_bottom"], best["ratio"]) == ("10kΩ", "10kΩ", "0.5")
    best = calculate("divider", vin="5V", vout="2.5V", current="1mA")["results"][0]
    assert 3.5e3 < number(best["r_top"]) + number(best["r_bottom"]) < 7e3


@pytest.mark.parametrize("inputs, says", [
    ({"vin": 5, "vout": 3.3}, "give total"),
    ({"vin": 5, "vout": 6, "total": "10k"}, "vout has to be below vin"),
    ({"vref": 0.8, "vout": 0.5, "r_bottom": "10k"}, "vout has to be above vref"),
    ({"vref": 0.8, "vout": 3.3, "vin": 5}, "without vin"),
    ({"total": "10k"}, "needs vin and vout"),
    ({"vin": 5, "vout": 3.3, "total": "10k", "series": "E10"}, "The series are E6"),
    ({"vin": 5, "vout": 3.3, "total": "10k", "tolerance": "a lot"}, "in percent"),
    ({"vin": 5, "vout": 3.3, "total": "10k", "resistor": "1k"}, "no input resistor"),
    ({"vin": "five", "vout": 3.3, "total": "10k"}, "vin = 'five' cannot be read"),
])
def test_divider_says_what_is_missing(inputs, says):
    with pytest.raises(KiCadError, match=says):
        calculate("divider", **inputs)


# --------------------------------------------------------------- filters


def test_rc_filter():
    answer = calculate("rc_filter", frequency="1kHz", c="100nF", at="10kHz")
    best = answer["results"][0]
    assert best["r"] == "1.58kΩ" and best["frequency"] == "1.007kHz"
    assert best["low_pass_at_that_frequency"] == "-20.0 dB"
    low, high = ends(best["worst_case"])
    assert low == pytest.approx(1007.3 / (1.01 * 1.1), rel=1e-3)
    assert high == pytest.approx(1007.3 / (0.99 * 0.9), rel=1e-3)
    for one in calculate("rc_filter", frequency="50Hz")["results"]:
        assert 1 / (2 * math.pi * number(one["r"]) * number(one["c"])) == pytest.approx(50, rel=0.02)
    assert calculate("rc_filter", r="10k", c="100n")["results"][0]["frequency"] == "159.2Hz"
    with pytest.raises(KiCadError, match="needs frequency"):
        calculate("rc_filter", r="10k")


def test_lc_filter():
    best = calculate("lc_filter", frequency="100kHz", l="10uH")["results"][0]
    assert (best["c"], best["frequency"], best["impedance"]) == ("270nF", "96.86kHz", "6.086Ω")
    for one in calculate("lc_filter", frequency="1MHz", impedance="50")["results"]:
        assert 25 <= number(one["impedance"]) <= 100 and abs(one["error_percent"]) < 12
    with pytest.raises(KiCadError, match="one of l, c and impedance"):
        calculate("lc_filter", frequency="1MHz")


# ---------------------------------------------------------- single parts


def test_led_resistor():
    best = calculate("led_resistor", supply="5V", vf="2V", current="10mA", series="E24")["results"][0]
    assert (best["resistance"], best["current"], best["error_percent"]) == ("300Ω", "10mA", 0.0)
    assert best["power_in_resistor"] == "30mW" and best["calculation"] == "(5V - 2V) / 300Ω = 10mA"
    row = calculate(
        "led_resistor", supply="24V", vf="2V", current="20mA", leds=3, vf_min="1.8V", vf_max="2.4V",
    )["results"][0]
    low, high = ends(row["worst_case"])
    assert row["resistance"] == "909Ω"
    assert low == pytest.approx((24 - 7.2) / (909 * 1.01), rel=1e-2)
    assert high == pytest.approx((24 - 5.4) / (909 * 0.99), rel=1e-2)
    known = calculate("led_resistor", supply="3.3V", vf="2V", resistance="1k")["results"][0]
    assert known["current"] == "1.3mA" and "error_percent" not in known
    with pytest.raises(KiCadError, match="not below the supply"):
        calculate("led_resistor", supply="3.3V", vf="3.4V", current="10mA")
    with pytest.raises(KiCadError, match="needs vf: the forward voltage"):
        calculate("led_resistor", supply="3.3V", current="10mA")


def test_pull_up():
    answer = calculate("pull_up", voltage="3.3V", speed="400kHz", capacitance="100pF")
    assert (answer["range"]["min"], answer["range"]["max"]) == ("966.7Ω", "3.541kΩ")
    values = [number(one["resistance"]) for one in answer["results"]]
    assert values == sorted(values) and values[0] == 1000 and values[-1] == 3300
    assert all(one["fits"] for one in answer["results"]) and "UM10204" in answer["notes"][0]
    known = calculate("pull_up", voltage="3.3V", speed="fast", capacitance="200p", resistance="10k")["results"][0]
    assert known["fits"] is False
    # 2mA at a fifth of the supply applies up to 2V.
    assert calculate("pull_up", voltage="1.8V", speed="standard", capacitance="50p")["range"]["min"] == "720Ω"
    slow = calculate("pull_up", voltage="1.8V", speed="fast-plus", capacitance="400p")
    assert slow["results"] == [] and any("No resistor fits" in note for note in slow["notes"])
    with pytest.raises(KiCadError, match="Above 1MHz"):
        calculate("pull_up", voltage="3.3V", speed="3.4MHz", capacitance="50p")
    with pytest.raises(KiCadError, match="needs capacitance"):
        calculate("pull_up", voltage="3.3V", speed="400kHz")


def test_crystal_load():
    best = calculate("crystal_load", load="18pF", stray="3pF", series="E24")["results"][0]
    assert (best["c"], best["load"], best["error_percent"]) == ("2 × 30pF", "18pF", 0.0)
    assert calculate("crystal_load", load="12.5p", stray="4p", c="22p")["results"][0]["load"] == "15pF"
    # The stray capacitance decides, so it is asked for and never guessed.
    with pytest.raises(KiCadError, match="needs stray"):
        calculate("crystal_load", load="18pF")
    with pytest.raises(KiCadError, match="Write the unit"):
        calculate("crystal_load", load=18, stray=3)


def test_lm317():
    # 1.25 V × (1 + 390 / 240) + 50 µA × 390 Ω, the other way round than a divider.
    answer = calculate("lm317", vout="3.3V", r_top="240")
    best = answer["results"][0]
    assert (best["r_top"], best["r_bottom"]) == ("240Ω", "392Ω") and best["calculation"].endswith("= 3.311V")
    assert calculate("lm317", r_top=240, r_bottom=720)["results"][0]["vout"] == "5.036V"
    assert answer["assumed"][:2] == ["vref: 1.25V, usual for an LM317", "adjust current: 50µA, usual for an LM317"]
    assert calculate("lm317", vout=5)["results"][0]["r_top"] == "240Ω"
    with pytest.raises(KiCadError, match="above vref"):
        calculate("lm317", vout=1)
    # Whoever takes a divider for it is told.
    assert "kind lm317" in calculate("divider", vref=1.25, vout=3.3, r_top=240)["notes"][0]
    assert not any("lm317" in note for note in calculate("divider", vin=12, vout=3.3, r_top="10k")["notes"])


# ---------------------------------------------------------- combinations


def test_two_parts_reach_a_value():
    best = calculate("parallel", value="3.14k")["results"][0]
    first, second = (parse_value(value) for value in best["values"])
    assert first * second / (first + second) == pytest.approx(3140, rel=1e-3) and abs(best["error_percent"]) < 0.1
    best = calculate("series", value="12.34k")["results"][0]
    assert sum(parse_value(value) for value in best["values"]) == pytest.approx(12340, rel=1e-3)
    best = calculate("parallel", value="8.2k", existing="10k")["results"][0]
    assert best["values"] == ["10kΩ", "45.3kΩ"]
    with pytest.raises(KiCadError, match="has to be above value"):
        calculate("parallel", value="8.2k", existing="4.7k")


def test_capacitors_add_up_side_by_side():
    assert calculate("parallel", values=["100nF", "10uF"])["results"][0]["total"] == "10.1µF"
    assert calculate("series", values=["100nF", "100nF"])["results"][0]["total"] == "50nF"
    assert calculate("parallel", values=["10k", "10k"])["results"][0]["total"] == "5kΩ"
    assert calculate("series", values=["10uH", "4.7uH"])["results"][0]["total"] == "14.7µH"
    with pytest.raises(KiCadError, match="list of values"):
        calculate("series", values=["10k"])


# ---------------------------------------------------------------- tracks


def test_trace_width():
    answer = calculate("trace_width", current="1A")
    assert "IPC-2221" in answer["formula"] and answer["results"][0]["width"] == "0.301mm"
    assert set(answer["assumed"]) == {"temperature rise: 10°C", "thickness: 35µm (1 oz) of copper", "layer: outer"}
    # The width that comes out carries the current when it is put back in.
    back = calculate("trace_width", current="1A", width=answer["results"][0]["width"])["results"][0]
    assert back["fits"] is True
    inner = calculate("trace_width", current="1A", layer="inner")["results"][0]
    assert float(inner["width"][:-2]) / 0.3004 == pytest.approx(2 ** (1 / 0.725), rel=1e-2)
    long = calculate("trace_width", current="1A", width="1mm", length="100mm", temperature_rise=10)["results"][0]
    assert number(long["resistance"]) == pytest.approx(1.72e-5 * (1 + 0.00393 * 15) * 100 / 0.035, rel=1e-2)
    assert any("outside" in note for note in calculate("trace_width", current="50A")["notes"])
    with pytest.raises(KiCadError, match="needs current"):
        calculate("trace_width")


# -------------------------------------------------------------- supplies


def test_heat():
    linear = calculate("heat", vin="12V", vout="3.3V", current="500mA", theta="62°C/W")["results"][0]
    assert (linear["power"], linear["chip_temperature"], linear["fits"]) == ("4.35W", "310°C", False)
    # The current that comes out brings it just to its limit.
    limit = calculate("heat", vin="12V", vout="3.3V", current=linear["highest_current"], theta=62)["results"][0]
    assert limit["chip_temperature"] == "125°C"
    without = calculate("heat", vin="5V", vout="3.3V", current="300mA", quiescent="5mA")
    assert without["results"][0]["power"] == "535mW" and any("Give theta" in note for note in without["notes"])
    switching = calculate("heat", vin="12V", vout="5V", current="3A", efficiency=90, theta=40, ambient=30)["results"][0]
    assert (switching["power"], switching["chip_temperature"], switching["fits"]) == ("1.67W", "97°C", True)
    assert calculate("heat", power="1.5W", theta=50)["results"][0]["chip_temperature"] == "115°C"
    with pytest.raises(KiCadError, match="above vout for a linear regulator"):
        calculate("heat", vin="3V", vout="5V", current="1A")
    with pytest.raises(KiCadError, match="above ambient"):
        calculate("heat", power="1W", ambient=130)


def test_buck():
    answer = calculate("buck", vin="24V", vout="5V", current="3A", frequency="500kHz")
    assert answer["on_time"] == "417ns" and answer["input_capacitor_rms_current"] == "1.22A"
    assert [one["inductance"] for one in answer["results"]] == ["6.8µH", "10µH", "15µH"]
    ten = answer["results"][1]
    assert number(ten["ripple_current"]) == pytest.approx(5 * (1 - 5 / 24) / 500e3 / 10e-6, rel=0.01)
    assert number(ten["peak_current"]) == pytest.approx(3 + number(ten["ripple_current"]) / 2, rel=0.01)
    assert number(ten["least_output_capacitance"]) == pytest.approx(number(ten["ripple_current"]) / 8 / 500e3 / 0.05, rel=0.01)
    [one] = calculate("buck", vin="12V", vout="3.3V", current="2A", frequency="1.2MHz", inductance="2.2uH")["results"]
    assert one["inductance"] == "2.2µH" and one["ripple_current"] == "906mA"
    with pytest.raises(KiCadError, match="above vout"):
        calculate("buck", vin="3V", vout="5V", current="1A", frequency="1MHz")


def test_boost():
    answer = calculate("boost", vin="3V", vout="5V", current="1A", frequency="1MHz")
    # 5 W at 90% from 3 V
    assert answer["input_current"] == "1.85A" and answer["duty_percent"] == 46
    assert [one["inductance"] for one in answer["results"]] == ["1.5µH", "2.2µH", "3.3µH"]
    assert number(answer["results"][1]["least_output_capacitance"]) == pytest.approx(0.46 / 1e6 / 0.05, rel=0.01)
    with pytest.raises(KiCadError, match="below vout"):
        calculate("boost", vin="5V", vout="5V", current="1A", frequency="1MHz")


def test_unknown_kinds_are_named():
    with pytest.raises(KiCadError, match="There is no calculation 'decoupling'. There are divider"):
        calculate("decoupling")


def test_every_kind_explains_itself_without_inputs():
    for kind in KINDS:
        with pytest.raises(KiCadError, match=f"{kind} needs"):
            calculate(kind)
