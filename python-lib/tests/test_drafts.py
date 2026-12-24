"""What a draft says about its nets, and drafts that are kept on disk."""

from __future__ import annotations

import pytest

from kiassist_utils.kicad.drafts import _not_announced
BEFORE = {
    ("U1", "1"): "+3V3", ("U1", "2"): "/SDA", ("U1", "3"): "Net-(U1-FB)", ("U1", "4"): "",
    ("U2", "1"): "+3V3", ("U2", "2"): "/SDA", ("R1", "1"): "Net-(U1-FB)", ("R1", "2"): "GND",
}


@pytest.mark.parametrize("after, nets, surprises", [
    # Unchanged, and values only.
    ({}, [], []),
    # A pull-up on two nets that are there.
    ({("R9", "1"): "+3V3", ("R9", "2"): "/SDA"}, ["+3V3", "SDA"], []),
    ({("R9", "1"): "+3V3", ("R9", "2"): "/SDA"}, ["sda"], ["R9.1 from not connected to +3V3"]),
    # New nets: KiCad's own names are fine, others have to be announced.
    ({("U1", "4"): "Net-(U1-EN)", ("R9", "1"): "Net-(U1-EN)"}, [], []),
    ({("U1", "4"): "/EN", ("R9", "1"): "/EN"}, [], ["R9.1 from not connected to /EN", "U1.4 from not connected to /EN"]),
    ({("U1", "4"): "/EN", ("R9", "1"): "/EN"}, ["EN"], []),
    # A net that only gets another name.
    ({("U1", "3"): "/FB", ("R1", "1"): "/FB"}, ["FB"], []),
    ({("U1", "3"): "/FB", ("R1", "1"): "/FB"}, [], ["R1.1 from Net-(U1-FB) to /FB", "U1.3 from Net-(U1-FB) to /FB"]),
    # Two nets that become one.
    ({("U1", "2"): "+3V3", ("U2", "2"): "+3V3"}, ["+3V3"], ["U1.2 from /SDA to +3V3", "U2.2 from /SDA to +3V3"]),
    # A pin that is taken off.
    ({("U2", "2"): ""}, ["SDA"], []),
    ({("U2", "2"): "unconnected-(U2-2)"}, [], ["U2.2 from /SDA to not connected"]),
])


def test_nets_that_change_without_being_named(after, nets, surprises):
    assert _not_announced(BEFORE, {**BEFORE, **after}, nets) == surprises


def test_removing_a_part_changes_its_nets():
    after = {pin: net for pin, net in BEFORE.items() if pin[0] != "U2"}
    assert _not_announced(BEFORE, after, ["SDA"]) == ["U2.1 from +3V3 to not connected"]
