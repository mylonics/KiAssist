"""The field calculation against formulas that are known to be right."""

from __future__ import annotations

import math

import pytest

from kiassist_utils.kicad.calculator import calculate
from kiassist_utils.kicad.impedance import CrossSection, line_of
from kiassist_utils.kicad.session import KiCadError


def _elliptic(k: float) -> float:
    """K(k) / K(k')"""
    def whole(k: float) -> float:
        a, b = 1.0, math.sqrt(1 - k * k)
        for _ in range(30):
            a, b = (a + b) / 2, math.sqrt(a * b)
        return math.pi / 2 / a

    return whole(k) / whole(math.sqrt(1 - k * k))


def _microstrip(w: float, h: float, er: float, t: float) -> float:
    """Hammerstad and Jensen, 1980: within 0.2% for a single track."""
    def air(u: float) -> float:
        f = 6 + (2 * math.pi - 6) * math.exp(-((30.666 / u) ** 0.7528))
        return 60 * math.log(f / u + math.sqrt(1 + 4 / u / u))

    u, thick = w / h, t / h
    wider = thick / math.pi * math.log(1 + 4 * math.e / (thick / math.tanh(math.sqrt(6.517 * u)) ** 2))
    u += wider * (1 + 1 / math.cosh(math.sqrt(er - 1))) / 2
    a = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    return air(u) / math.sqrt((er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b))


@pytest.mark.parametrize(("w", "h", "er", "t"), [
    (0.2, 0.2, 4.3, 0.035), (0.35, 0.21, 4.4, 0.035), (3, 1.51, 4.5, 0.035), (0.15, 1.51, 4.5, 0.035), (0.1, 0.1, 4.2, 0.018),
])
def test_a_track_on_an_outer_layer(w, h, er, t):
    assert line_of(CrossSection(w, h, er, t)).impedance == pytest.approx(_microstrip(w, h, er, t), rel=0.005)


@pytest.mark.parametrize(("w", "room"), [(0.2, 0.5), (1, 1), (0.1, 1)])
def test_a_thin_track_between_planes(w, room):
    """Cohn, 1954: exact."""
    exact = 30 * math.pi / math.sqrt(4.3) * _elliptic(1 / math.cosh(math.pi * w / 2 / room))
    line = line_of(CrossSection(w, room / 2, 4.3, 0.0002, second_height=room / 2 - 0.0002))
    assert line.impedance == pytest.approx(exact, rel=0.005) and line.epsilon_effective == 4.3


@pytest.mark.parametrize(("w", "gap", "h", "er"), [(1, 0.2, 1.51, 4.5), (0.3, 0.15, 0.2, 4.3), (2, 0.3, 1.51, 4.5)])
def test_a_thin_track_with_ground_beside_it(w, gap, h, er):
    k, below = w / (w + 2 * gap), math.tanh(math.pi * w / 4 / h) / math.tanh(math.pi * (w / 2 + gap) / 2 / h)
    a, b = _elliptic(k), _elliptic(below)
    known = 60 * math.pi / math.sqrt(1 + b / (a + b) * (er - 1)) / (a + b)
    assert line_of(CrossSection(w, h, er, 0.0005, coplanar_gap=gap)).impedance == pytest.approx(known, rel=0.01)


def test_pairs():
    # A finite difference solution gives 109 and 129 ohms.
    assert line_of(CrossSection(0.2, 0.2, 4.3, gap=0.2)).impedance == pytest.approx(109, rel=0.015)
    assert line_of(CrossSection(0.15, 1.51, 4.5, gap=0.165)).impedance == pytest.approx(129, rel=0.015)
    # Tracks that are far apart do not know of each other.
    single = line_of(CrossSection(0.2, 0.2, 4.3)).impedance
    assert line_of(CrossSection(0.2, 0.2, 4.3, gap=4)).impedance == pytest.approx(2 * single, rel=0.015)


@pytest.mark.parametrize("shape", [
    CrossSection(0.2, 0.2, 4.3), CrossSection(0.2, 0.2, 4.3, gap=0.2), CrossSection(0.15, 1.51, 4.5, gap=0.165, coplanar_gap=0.15),
    CrossSection(0.3, 0.2, 4.3, coplanar_gap=0.3),
])
def test_solder_mask_lowers_it_a_little(shape):
    bare = line_of(shape).impedance
    last = bare
    for mask in (0.01, 0.02, 0.03, 0.05, 0.08):
        covered = line_of(CrossSection(**{**shape.__dict__, "mask": mask})).impedance
        # No jump either where the mask begins to fill the gaps.
        assert 0.95 * last < covered < last
        last = covered


def test_from_impedance_to_width_and_back():
    found = calculate("impedance", target="90 ohm", gap="0.15mm", height="0.2104mm")
    [best] = found["results"]
    assert best["differential_impedance"] == "90.0Ω" and best["gap"] == "0.15mm" and 0.2 < float(best["width"][:-2]) < 0.28
    assert found["assumed"] == [
        "epsilon r: 4.4, usual for FR4", "mask: 20µm of solder mask over the tracks", "thickness: 35µm (1 oz) of copper",
    ]
    back = calculate("impedance", width=best["width"], gap=best["gap"], height="0.2104mm", epsilon_r=4.4)["results"][0]
    assert back["differential_impedance"] == "90.0Ω" and "error_percent" not in back
    gap = calculate("impedance", target=90, width="0.2mm", pair=True, height="0.2104mm")["results"][0]
    assert float(gap["gap"][:-2]) < 0.15 and abs(gap["error_percent"]) < 0.5
    single = calculate("impedance", target=50, height="0.2104mm", mask="none")["results"][0]
    assert _microstrip(float(single["width"][:-2]), 0.2104, 4.4, 0.035) == pytest.approx(50, abs=0.3)


@pytest.mark.parametrize(("inputs", "message"), [
    ({"target": 50}, "needs height"), ({"height": 0.2}, "needs target"), ({"height": 0.1, "target": 300}, "No width from 0.05 to 8 mm"),
    ({"height": 0.2, "target": 90, "pair": True}, "needs its gap or its width"), ({"height": 0.2, "width": 0.2, "pair": True}, "needs its gap"),
    ({"height": 0.2, "width": 0.2, "second_height": 0.2, "coplanar_gap": 0.2}, "outer layer"), ({"height": 210, "width": 0.2}, "in mm"),
    ({"height": 0.2, "width": 0.2, "epsilon_r": 0.5}, "below 1"),
])
def test_what_is_missing_or_wrong(inputs, message):
    with pytest.raises(KiCadError, match=message):
        calculate("impedance", **inputs)
