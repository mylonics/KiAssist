"""The KiCad that is started ahead."""

from __future__ import annotations

import threading
from typing import Any, List

import pytest

from kiassist_utils.kicad import session, spare as spare_module
from kiassist_utils.kicad.spare import SpareKiCad, library_state

from .kicad_drawings import empty_schematic


class _KiCad:
    def __init__(self) -> None:
        self.closed = threading.Event()

    def close(self) -> None:
        self.closed.set()


@pytest.fixture
def started(monkeypatch) -> List[_KiCad]:
    """Replace KiCad, and return those that were started."""
    made: List[_KiCad] = []

    def start(libraries: str = "", path: Any = "") -> _KiCad:
        assert libraries == "all"
        made.append(_KiCad())
        return made[-1]

    monkeypatch.setattr(session, "start_windowless", start)
    monkeypatch.setattr(spare_module, "library_state", lambda: [])
    monkeypatch.setattr(spare_module, "_memory", lambda: 0)
    return made


def test_one_waits_and_is_used_once(started):
    spare = SpareKiCad()
    assert spare.take() is None
    spare.prepare()
    spare.prepare()
    kicad = spare.take()
    assert started == [kicad] and not kicad.closed.is_set()
    assert spare.take() is None


def test_it_does_not_wait_forever(started, monkeypatch):
    monkeypatch.setattr(spare_module, "_WAITS_S", 0.05)
    spare = SpareKiCad()
    spare.prepare()
    waiting = spare._waiting
    waiting._timer.join(5)
    assert started[0].closed.wait(5)
    assert spare.take() is None


def test_it_is_closed_with_kiassist(started):
    spare = SpareKiCad()
    spare.prepare()
    spare.close()
    assert started[0].closed.wait(5)
    spare.close()


def test_a_changed_library_needs_a_new_one(started, monkeypatch):
    state = ["old"]
    monkeypatch.setattr(spare_module, "library_state", lambda: list(state))
    spare = SpareKiCad()
    spare.prepare()
    spare._waiting._kicad.result(5)
    state[0] = "new"
    assert spare.take() is None
    assert started[0].closed.is_set()


def test_one_that_does_not_start_is_no_problem(started, monkeypatch):
    def fail(*_: Any) -> None:
        raise OSError("no KiCad")

    monkeypatch.setattr(session, "start_windowless", fail)
    spare = SpareKiCad()
    spare.prepare()
    assert spare.take() is None
    spare.prepare()
    spare.close()


def test_small_computers_do_without(started, monkeypatch):
    monkeypatch.setattr(spare_module, "_memory", lambda: 8 * 1024**3)
    spare = SpareKiCad()
    spare.prepare()
    assert spare.take() is None and not started


def test_libraries_of_the_user_are_watched(tmp_path, monkeypatch):
    settings = tmp_path / "settings"
    settings.mkdir()
    own = tmp_path / "Own.kicad_sym"
    own.write_text("(kicad_symbol_lib)", encoding="utf-8")
    (settings / "sym-lib-table").write_text(
        f'(sym_lib_table (version 7)\n  (lib (name "Own") (type "KiCad") (uri "{own.as_posix()}") (options "") (descr ""))\n)\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("kiassist_utils.kicad_parser.library._kicad_config_dir", lambda: settings)
    before = library_state()
    assert library_state() == before
    own.write_text("(kicad_symbol_lib (symbol))", encoding="utf-8")
    assert library_state() != before


@pytest.mark.kicad
def test_a_design_opens_in_it(tmp_path, monkeypatch):
    spare = SpareKiCad()
    monkeypatch.setattr(spare_module, "spare", spare)
    monkeypatch.setattr(spare_module, "_memory", lambda: 0)
    spare.prepare()
    waiting = spare._waiting._kicad.result(30)
    with session.windowless(empty_schematic(tmp_path / "design"), libraries="symbol", scratch=True) as kicad:
        assert kicad is waiting
        assert not list(kicad.get_schematic().get_symbols())
    with session.windowless(tmp_path / "design" / "empty.kicad_sch") as kicad:
        assert kicad is not waiting
