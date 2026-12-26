"""KiCads that stay for the next tool."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, List

import pytest

from kiassist_utils.kicad import kept as kept_module, server, session
from kiassist_utils.kicad.circuit import read_circuit
from kiassist_utils.kicad.drafts import DraftStore
from kiassist_utils.kicad.kept import KeptKiCads, library_state
from kiassist_utils.kicad.session import KiCadError, windowless
from kiassist_utils.mcp_server import in_process_call

from .kicad_drawings import empty_schematic, libraries

FIXTURES = Path(__file__).parent / "fixtures"


class _KiCad:
    """Stands for a ``kipy.KiCad``."""

    def __init__(self, libraries: str, path: Any) -> None:
        self.libraries = libraries
        self.opened = [str(path)] if path else []
        self.closed = threading.Event()

    def close(self) -> None:
        self.closed.set()


@pytest.fixture
def keeper(monkeypatch) -> KeptKiCads:
    keeper = KeptKiCads()
    monkeypatch.setattr(kept_module, "kept", keeper)
    monkeypatch.setattr(kept_module, "_STAY", True)
    monkeypatch.setattr(kept_module, "_memory", lambda: 0)
    yield keeper
    keeper.close()


@pytest.fixture
def started(monkeypatch, keeper) -> List[_KiCad]:
    """Replace KiCad, and return those that were started."""
    made: List[_KiCad] = []

    def start(libraries: str = "", path: Any = "") -> _KiCad:
        made.append(_KiCad(libraries, path))
        return made[-1]

    def open_in(kicad: _KiCad, path: Any, libraries: bool) -> bool:
        kicad.opened.append(str(path))
        return True

    monkeypatch.setattr(session, "start_windowless", start)
    monkeypatch.setattr(session, "_open_in", open_in)
    monkeypatch.setattr(kept_module, "surroundings", lambda: "same")
    monkeypatch.setattr(kept_module, "_close_designs", lambda kicad: True)
    return made


def test_one_is_used_again(started):
    with windowless("a.kicad_sch"):
        pass
    with windowless("b.kicad_sch"):
        pass
    assert [kicad.opened for kicad in started] == [["a.kicad_sch", "b.kicad_sch"]]
    with windowless("a.kicad_sch"), windowless("b.kicad_sch"), windowless("c.kicad_sch"):
        assert len(started) == 3
    # No more than two of them wait.
    assert [kicad.closed.is_set() for kicad in started].count(True) == 1


def test_one_with_libraries_is_another_and_has_them_all(started):
    with windowless("a.kicad_sch"):
        pass
    with windowless("a.kicad_sch", libraries="symbol"):
        pass
    with windowless("a.kicad_pcb", libraries="footprint"):
        pass
    assert [kicad.libraries for kicad in started] == ["", "all"]


def test_one_in_which_a_tool_failed_is_not_used_again(started):
    with pytest.raises(ValueError):
        with windowless("a.kicad_sch"):
            raise ValueError
    assert started[0].closed.is_set()
    with windowless("a.kicad_sch") as kicad:
        assert kicad is started[1]


def test_one_that_cannot_open_a_design_is_replaced(started, monkeypatch):
    with windowless("a.kicad_sch"):
        pass
    monkeypatch.setattr(session, "_open_in", lambda *_: False)
    with windowless("b.kicad_sch") as kicad:
        assert kicad is started[1] and kicad.opened == ["b.kicad_sch"]
    assert started[0].closed.wait(5)


def test_one_that_does_not_close_a_design_is_not_used_again(started, monkeypatch):
    monkeypatch.setattr(kept_module, "_close_designs", lambda kicad: False)
    with windowless("a.kicad_sch"):
        pass
    assert started[0].closed.is_set()


def test_it_does_not_stay_forever(started, monkeypatch):
    monkeypatch.setattr(kept_module, "_WAITS_S", 0.05)
    with windowless("a.kicad_sch"):
        pass
    assert started[0].closed.wait(5)
    monkeypatch.setattr(kept_module, "_WAITS_S", 60)
    monkeypatch.setattr(kept_module, "_MOST_USES", 2)
    for _ in range(3):
        with windowless("a.kicad_sch"):
            pass
    assert [len(kicad.opened) for kicad in started] == [1, 2, 1]


def test_it_is_closed_with_kiassist(started, keeper):
    with windowless("a.kicad_sch"):
        pass
    keeper.prepare()
    keeper._waiting[True][0].kicad  # noqa: B018 - waits for it
    keeper.close()
    assert len(started) == 2 and all(kicad.closed.is_set() for kicad in started)
    keeper.close()


def test_a_changed_library_needs_a_new_one(started, monkeypatch):
    for libraries in ("", "symbol"):
        with windowless("a.kicad_sch", libraries=libraries):
            pass
    monkeypatch.setattr(kept_module, "surroundings", lambda: "other")
    for libraries in ("", "symbol"):
        with windowless("a.kicad_sch", libraries=libraries):
            pass
    assert len(started) == 4
    assert started[0].closed.wait(5) and started[1].closed.wait(5)


def test_one_is_started_ahead(started, keeper):
    keeper.prepare()
    keeper.prepare()
    with windowless("a.kicad_sch", libraries="symbol") as kicad:
        keeper.prepare()  # it comes back
        assert started == [kicad]
    keeper.prepare()
    assert len(started) == 1


def test_one_that_does_not_start_is_no_problem(started, keeper, monkeypatch):
    def fail(*_: Any) -> None:
        raise KiCadError("no KiCad")

    monkeypatch.setattr(session, "start_windowless", fail)
    keeper.prepare()
    with pytest.raises(KiCadError, match="no KiCad"):
        with windowless("a.kicad_sch", libraries="symbol"):
            pass
    assert not keeper._in_use and not keeper._waiting[True]
    keeper.prepare()


def test_small_computers_do_without(started, keeper, monkeypatch):
    monkeypatch.setattr(kept_module, "_memory", lambda: 8 * 1024**3)
    keeper.prepare()
    assert not started
    for _ in range(2):
        with windowless("a.kicad_sch", libraries="symbol"):
            pass
        with windowless("a.kicad_sch"):
            pass
    # Those without libraries are small.
    assert [kicad.libraries for kicad in started] == ["symbol", "", "symbol"]


def test_nothing_stays_on_windows(started, keeper, monkeypatch):
    monkeypatch.setattr(kept_module, "_STAY", False)
    keeper.prepare()
    with windowless("a.kicad_sch", libraries="symbol"):
        pass
    with windowless("a.kicad_pcb", libraries="footprint"):
        pass
    assert [kicad.libraries for kicad in started] == ["all", "footprint"]
    assert all(kicad.closed.is_set() for kicad in started)


def test_libraries_of_the_user_are_watched(tmp_path, monkeypatch):
    settings = tmp_path / "settings"
    settings.mkdir()
    own = tmp_path / "Own.kicad_sym"
    own.write_text("(kicad_symbol_lib)", encoding="utf-8")

    def list_one(name: str) -> None:
        (settings / "sym-lib-table").write_text(
            f'(sym_lib_table (version 7)\n  (lib (name "{name}") (type "KiCad") (uri "{own.as_posix()}") (options "") (descr ""))\n)\n',
            encoding="utf-8",
        )

    list_one("Own")
    monkeypatch.setattr("kiassist_utils.kicad_parser.library._kicad_config_dir", lambda: settings)
    before = library_state()
    assert any(str(own) == one[0] for one in before if one) and library_state() == before
    own.write_text("(kicad_symbol_lib (symbol))", encoding="utf-8")
    assert library_state() != before
    before = library_state()
    list_one("Another")
    assert library_state() != before
    before = library_state()
    common = settings / "kicad_common.json"
    common.write_text('{"environment": {"vars": null}, "system": {"language": "English"}}', encoding="utf-8")
    assert library_state() == before  # KiCad writes its settings often
    common.write_text('{"environment": {"vars": {"MINE": "/somewhere"}}}', encoding="utf-8")
    assert library_state() != before


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends them by itself")
def test_a_kicad_that_was_left_behind_is_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_folder", lambda: tmp_path)
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()

    def runs_for(owner: int) -> "tuple[subprocess.Popen, Path]":
        socket = tmp_path / f"{owner}-0123abcd.sock"
        socket.touch()
        command = [sys.executable, "-c", "import time; time.sleep(60)", "api-server", "--socket", str(socket), "/a b.kicad_sch"]
        return subprocess.Popen(command), socket

    (left, left_socket), (mine, my_socket) = runs_for(gone.pid), runs_for(os.getpid())
    try:
        assert sorted(server._running()) == sorted([(gone.pid, left.pid), (os.getpid(), mine.pid)])
        killed: List[int] = []
        # The test is its parent and has to pick it up, which kill_pid would wait for.
        monkeypatch.setattr(server, "kill_pid", lambda pid: killed.append(pid))
        server.end_leftovers()
        assert killed == [left.pid]
        assert not left_socket.exists() and my_socket.exists()
    finally:
        for process in (left, mine):
            process.kill()
            process.wait()


@pytest.mark.kicad
class TestWithKiCad:
    def test_designs_follow_each_other(self, tmp_path, keeper):
        with windowless(empty_schematic(tmp_path / "design"), libraries="symbol") as first:
            assert not list(first.get_schematic().get_symbols())
        copy = tmp_path / "copy"
        shutil.copytree(FIXTURES / "kicad11", copy)
        with windowless(copy / "kicad11.kicad_sch", libraries="symbol") as kicad:
            assert kicad is first
            symbols = list(kicad.get_schematic().get_symbols())
            assert symbols
            kicad.get_schematic().remove_items(symbols[:1])  # and not saved
        assert not list(copy.glob("~*"))
        with windowless(copy / "kicad11.kicad_pcb", libraries="footprint") as kicad:
            assert kicad is first and kicad.get_board().get_footprints()
        with windowless(copy / "kicad11.kicad_sch", libraries="symbol") as kicad:
            assert len(list(kicad.get_schematic().get_symbols())) == len(symbols)

    def test_libraries_of_the_project_are_loaded_both(self, tmp_path, keeper):
        """ERC missed one of KiCad's own that a project lists as well, as some of KiCad's examples do."""
        root = empty_schematic(tmp_path / "design")
        (root.parent / "Mine.pretty").mkdir()
        name = "R_0603_1608Metric"
        shutil.copy(libraries() / "footprints" / "Resistor_SMD.pretty" / f"{name}.kicad_mod", root.parent / "Mine.pretty")
        (root.parent / "fp-lib-table").write_text(
            '(fp_lib_table (version 7) (lib (name "Resistor_SMD") (type "KiCad") (uri "${KIPRJMOD}/Mine.pretty") (options "") (descr "")))',
            encoding="utf-8",
        )

        def problems(footprint: str) -> List[str]:
            part = {"action": "add_symbol", "lib_id": "Device:R", "name": "new", "x": 100, "y": 100, "footprint": footprint}
            return [issue.message for issue in DraftStore().make(str(root), [part]).new_issues]

        keeper.prepare()  # it has the libraries of KiCad before it sees the project
        assert not [text for text in problems(f"Resistor_SMD:{name}") if "footprint" in text.lower()]
        assert any("Other" in text for text in problems("Other:R"))
        assert keeper._waiting[True][0].uses == 2

    def test_a_part_of_the_project_that_was_changed_is_read_again(self, tmp_path, keeper):
        """The tools for symbols and footprints write into the libraries that a kept KiCad had open."""
        root = empty_schematic(tmp_path / "design")
        symbols, footprint = root.parent / "Mine.kicad_sym", root.parent / "Mine.pretty" / "X.kicad_mod"
        for table, kind, uri in (("sym", "sym", symbols.name), ("fp", "fp", footprint.parent.name)):
            (root.parent / f"{table}-lib-table").write_text(
                f'({kind}_lib_table (version 7) (lib (name "Mine") (type "KiCad") (uri "${{KIPRJMOD}}/{uri}") (options "") (descr "")))',
                encoding="utf-8",
            )

        def call(tool: str, **arguments: Any) -> None:
            answer = asyncio.run(in_process_call(tool, arguments))
            assert answer["status"] == "ok", answer

        def pins() -> List[str]:
            part = {"action": "add_symbol", "lib_id": "Mine:X", "name": "new", "x": 100, "y": 100, "footprint": "Mine:X"}
            store = DraftStore()
            draft = store.make(str(root), [part])
            assert not [issue.message for issue in draft.new_issues if "footprint" in issue.message.lower()]
            store.place(draft.id)
            found = sorted(f"{pin.number} {pin.name}" for pin in read_circuit(root).parts["U1"].pins)
            store.undo(draft.id)
            return found

        call("symbol_lib_create_symbol", path=str(symbols), name="X", pins=[{"number": "1", "name": "A", "type": "input"}])
        call("footprint_create", path=str(footprint), name="X", pads=[{"numbers": "1", "x": 0, "y": 0, "width": 1, "height": 1}], body=[2, 2])
        assert pins() == ["1 A"]
        [one] = keeper._waiting[True]
        more = [{"number": "2", "name": "Y", "type": "output"}]
        call("symbol_lib_modify_symbol", path=str(symbols), name="X", pins=[{"number": "1", "name": "B"}], add_pins=more)
        assert pins() == ["1 B", "2 Y"]
        assert keeper._waiting[True] == [one]  # it is still the same KiCad

    def test_it_says_why_a_design_does_not_open(self, tmp_path, keeper):
        with windowless():
            pass
        broken = tmp_path / "broken.kicad_sch"
        broken.write_text("(nothing", encoding="utf-8")
        with pytest.raises(KiCadError, match="could not open broken.kicad_sch"):
            with windowless(broken):
                pass

    def test_a_kicad_ends_with_its_kiassist(self, tmp_path):
        """One that is killed cannot stop its KiCad.  The next one does."""
        code = (
            "import sys, time\nfrom kiassist_utils.kicad.session import start_windowless\n"
            "kicad = start_windowless()\nprint(kicad._server._process.pid, flush=True)\ntime.sleep(60)"
        )
        other = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1])
        pid = int(other.stdout.readline())
        assert server.pid_alive(pid)
        other.kill()
        other.wait()
        server.end_leftovers()
        deadline = time.monotonic() + 5
        while server.pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not server.pid_alive(pid)

