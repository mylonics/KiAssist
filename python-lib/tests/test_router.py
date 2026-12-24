"""Routing a board.  A stand-in plays the router; the board and its DRC are the real KiCad 11 without a window."""

from __future__ import annotations

import hashlib
import json
import sys
import tarfile
import threading
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

import pytest

from kiassist_utils.cancellation import Cancelled, cancel_scope
from kiassist_utils.kicad import router, router_install
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.router_install import Download, find_router, install_router, remove_router, router_status, run_program
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import KiCadError

#: It writes what the test put beside it into the board, and what it was given into ``seen.json``.
_STAND_IN = """
import json, os, re, sys
from pathlib import Path
here = Path(__file__).resolve().parent
names = [name for name in sys.argv[1:] if name.endswith(".kicad_pcb")]
board = Path(names[0]).read_text(encoding="utf-8")
settings = json.loads(Path(names[0]).with_suffix(".kicad_pro").read_text(encoding="utf-8"))
(here / "seen.json").write_text(json.dumps({
    "arguments": sys.argv[1:], "board": board, "settings": settings, "environment": sorted(os.environ)}))
answer = here / "answer.txt"
if not answer.exists():
    print("This board is too strange")
    sys.exit(3)
end = board.rstrip().rindex(")")
Path(names[1]).write_text(board[:end] + answer.read_text(encoding="utf-8") + ")", encoding="utf-8")
"""


def _id(number: int) -> str:
    return f"99999999-0000-4000-8000-{number:012d}"


def _track(number: int, net: str, *points: Any, layer: str = "F.Cu") -> str:
    return "".join(
        f'(segment (start {a}) (end {b}) (width 0.2) (layer "{layer}") (net "{net}") (uuid "{_id(number + i)}"))\n'
        for i, (a, b) in enumerate(zip(points, points[1:]))
    )


def _via(number: int, net: str, at: str) -> str:
    return f'(via (at {at}) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "{_id(number)}"))\n'


def _resistor(name: str, x: float, y: float, one: str, two: str) -> str:
    number = int(name[1:])
    return (
        f'(footprint "Test:R" (layer "F.Cu") (uuid "{_id(1000 + number)}") (at {x} {y}) '
        f'(property "Reference" "{name}" (at 0 -2 0) (layer "F.SilkS") (uuid "{_id(1100 + number)}")) (attr smd) '
        f'(pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Mask") (net "{one}") (uuid "{_id(1200 + number)}")) '
        f'(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Mask") (net "{two}") (uuid "{_id(1300 + number)}")))'
    )


#: R1 and R2 above each other, R3 and R4 to their right.  A joins the left pads, B is across, C is routed already.
_PARTS = (("R1", 100, 100, "A", "B"), ("R2", 100, 110, "A", "GND"), ("R3", 110, 100, "C", "GND"), ("R4", 110, 110, "C", "B"))


def _board(folder: Path, outline: str = '(gr_rect (start 90 90) (end 120 120) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))') -> Path:
    folder.mkdir(exist_ok=True)
    file = folder / "small.kicad_pcb"
    file.write_text(
        '(kicad_pcb (version 20250901) (generator "pcbnew") (general (thickness 1.6)) (paper "A4") '
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (1 "F.Mask" user) (3 "B.Mask" user) (5 "F.SilkS" user) '
        '(7 "B.SilkS" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user)) (setup (pad_to_mask_clearance 0)) '
        f'{outline} {" ".join(_resistor(*part) for part in _PARTS)} {_track(1, "C", "109 100", "109 110")})', encoding="utf-8",
    )
    file.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    return file


@pytest.fixture
def stand_in(_isolated_kiassist_home: Path) -> Path:
    """Install a program that behaves like the router, and return its folder."""
    folder = _isolated_kiassist_home / "router" / router_install.ROUTER_VERSION
    scripts = folder / "plugins" / "py_router"
    scripts.mkdir(parents=True)
    python = router_install._python_of(folder)
    python.parent.mkdir(parents=True)
    if sys.platform == "win32":
        pytest.skip("Python cannot be linked on Windows")
    python.symlink_to(sys.executable)
    for name in ("autoroute.py", "route.py"):
        (scripts / name).write_text(_STAND_IN, encoding="utf-8")
    (folder / "router.json").write_text("{}", encoding="utf-8")
    assert find_router() is not None
    return scripts


def _seen(scripts: Path) -> Dict[str, Any]:
    return json.loads((scripts / "seen.json").read_text(encoding="utf-8"))


@pytest.mark.kicad
class TestRouting:
    def test_only_what_keeps_the_rules_stays(self, tmp_path, stand_in, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
        # A goes down on the left, with a via that leads nowhere.  B crosses the track of C that is there.
        # GND passes below it, with holes that are too small for this board.
        (stand_in / "answer.txt").write_text(
            _track(10, "A", "99 100", "98 101", "98 109", "99 110")
            + _track(20, "B", "101 100", "103 105", "111 105", "111 110")
            + _via(25, "A", "98 105") + _track(30, "GND", "101 110", "105 113") + _via(40, "GND", "105 113")
            + _track(45, "GND", "105 113", "113 113", layer="B.Cu") + _via(48, "GND", "113 113")
            + _track(50, "GND", "113 113", "113 100", "111 100"), encoding="utf-8",
        )
        file = _board(tmp_path / "small")
        draft = drafts.make(str(file), [{"action": "route"}])

        assert draft.sentences == ["Route the board with 7 track pieces, 2 vias: 2 of 3 open connections made"]
        assert draft.notes[:-1] == [
            "1 connection is still open: B. Some were routed, but broke the rules of the board or led nowhere, and were taken out again."
        ]
        # A missing connection that was missing before is not a new error.
        assert draft.new_issues == [] and len(draft.fixed_issues) == 2
        assert Counter((item.kind, item.wrapper.net.name) for item in draft.changes.created) == {
            ("Track", "A"): 3, ("Track", "GND"): 4, ("Via", "GND"): 2,
        }
        assert not draft.changes.removed and not draft.changes.updated
        vias = [item.wrapper for item in draft.changes.created if item.kind == "Via"]
        assert {(via.drill_diameter, via.diameter) for via in vias} == {(300_000, 500_000)}

        seen = _seen(stand_in)
        assert seen["board"].count("(locked yes)") == 1  # the track that was there
        assert seen["settings"]["kicad_routing_tools"] == {"same_net_pad_clearance": 0.1}
        assert seen["settings"]["net_settings"]["classes"], "the router needs the sizes"
        assert "ANTHROPIC_API_KEY" not in seen["environment"]
        assert "--board-rules" in seen["arguments"]

        before = file.read_bytes()
        drafts.place(draft.id)
        assert file.read_bytes().count(b"(segment") == 8 and b"(locked yes)" not in file.read_bytes()
        drafts.undo(draft.id)
        assert file.read_bytes() == before

    def test_single_nets(self, tmp_path, stand_in):
        (stand_in / "answer.txt").write_text(_track(10, "A", "99 100", "99 110"), encoding="utf-8")
        file = _board(tmp_path / "small")
        draft = drafts.make(str(file), [{"action": "route", "nets": ["A"]}])
        assert draft.sentences == ["Route A with 1 track piece, 0 vias: 1 of 1 open connections made"]
        assert not any("open" in note for note in draft.notes[:-1])
        arguments = _seen(stand_in)["arguments"]
        assert arguments[arguments.index("--nets"):] == ["--nets", "A"]
        with pytest.raises(EditError, match="nothing to route: C is connected already"):
            drafts.make(str(file), [{"action": "route", "nets": ["C"]}])

    def test_copper_areas_come_along(self, tmp_path, stand_in):
        (stand_in / "answer.txt").write_text(
            f'(zone (net "GND") (layer "F.Cu") (uuid "{_id(60)}") (hatch edge 0.5) (connect_pads yes (clearance 0.3)) '
            '(min_thickness 0.15) (fill yes (thermal_gap 0.2) (thermal_bridge_width 0.2)) '
            "(polygon (pts (xy 91 91) (xy 119 91) (xy 119 119) (xy 91 119))))", encoding="utf-8",
        )
        draft = drafts.make(str(_board(tmp_path / "small")), [{"action": "route"}])
        [zone] = [item.wrapper for item in draft.changes.created]
        assert (zone.net.name, zone.clearance, zone.min_thickness) == ("GND", 300_000, 150_000)
        assert "The router added copper areas: GND on F.Cu." in draft.notes
        assert draft.new_issues == []

    def test_what_cannot_be_routed(self, tmp_path, stand_in):
        with pytest.raises(EditError, match="no outline yet"):
            drafts.make(str(_board(tmp_path / "none", outline="")), [{"action": "route"}])
        small = '(gr_rect (start 90 90) (end 105 120) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))'
        with pytest.raises(EditError, match="R3, R4 are outside the board. Place the parts first"):
            drafts.make(str(_board(tmp_path / "small", outline=small)), [{"action": "route"}])
        with pytest.raises(EditError, match="gave no result for this board"):
            drafts.make(str(_board(tmp_path / "strange")), [{"action": "route"}])
        (stand_in / "answer.txt").write_text("", encoding="utf-8")
        with pytest.raises(EditError, match="found no way"):
            drafts.make(str(_board(tmp_path / "full")), [{"action": "route"}])
        remove_router()
        with pytest.raises(EditError, match="router_install downloads it after the user has agreed"):
            drafts.make(str(_board(tmp_path / "missing")), [{"action": "route"}])


# ------------------------------------------------------------- running it


def test_locks_what_is_there():
    text = '(kicad_pcb\n\t(segment\n\t\t(start 1 2)\n\t\t(net "A")\n\t)\n\t(via\n\t\t(at 1 2)\n\t\t(locked yes)\n\t)\n\t(gr_line\n\t\t(start 1 2)\n\t)\n)\n'
    locked = router._with_locked_copper(text)
    assert locked.count("(locked yes)") == 2
    assert '(net "A")\n\t\t(locked yes)\n\t)\n\t(via' in locked


def _python(tmp_path: Path, code: str, **more: Any) -> int:
    return run_program(
        [sys.executable, "-c", code], log=tmp_path / "log", folder=tmp_path, **{"timeout_s": 30, **more},
    )


def test_run_program(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("PYTHONPATH", "/somewhere")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy")
    show = "import os; print(sorted(set(os.environ) & {'OPENAI_API_KEY', 'PYTHONPATH', 'HTTPS_PROXY'})); print(os.environ['HOME'])"
    assert _python(tmp_path, show) == 0
    assert (tmp_path / "log").read_text().splitlines() == ["[]", str(tmp_path)]
    assert _python(tmp_path, show, network=True) == 0
    assert (tmp_path / "log").read_text().splitlines()[0] == "['HTTPS_PROXY']"
    assert _python(tmp_path, "raise SystemExit(4)") == 4


def test_run_program_ends(tmp_path):
    with pytest.raises(TimeoutError):
        _python(tmp_path, "import time; time.sleep(60)", timeout_s=0.3)
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    with cancel_scope(stop), pytest.raises(Cancelled):
        _python(tmp_path, "import time; time.sleep(60)")


# ------------------------------------------------------------- installing


def _served(path: Path, **more: Any) -> Download:
    content = path.read_bytes()
    return Download(path.as_uri(), **{"sha256": hashlib.sha256(content).hexdigest(), "size": len(content), **more})


@pytest.fixture
def release(tmp_path, monkeypatch) -> Path:
    """A small release, and a Python that is really a script."""
    if sys.platform == "win32":
        pytest.skip("needs a shell script")
    archive = tmp_path / "router.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("plugins/py_router/autoroute.py", "")
        packed.writestr("plugins/rust_router/part.so", "compiled")
    script = tmp_path / "python3"
    script.write_text('#!/bin/sh\necho "$@" >> "$(dirname "$0")/calls"\n', encoding="utf-8")
    script.chmod(0o755)
    python = tmp_path / "python.tar.gz"
    with tarfile.open(python, "w:gz") as packed:
        packed.add(script, "python/bin/python3")
    monkeypatch.setattr(router_install, "_ROUTER", _served(archive))
    monkeypatch.setattr(router_install, "_PLATFORMS", {router_install._platform(): (_served(python), "part.so")})
    return tmp_path


def test_install_and_remove(release, _isolated_kiassist_home):
    old = _isolated_kiassist_home / "router" / "0.1"
    old.mkdir(parents=True)
    assert router_status()["installed"] is False and router_status()["supported"]
    assert install_router()["installed"] is True
    found = find_router()
    calls = (found.python.parent / "calls").read_text(encoding="utf-8")
    assert "--require-hashes --only-binary=:all: --no-deps" in calls
    assert (found.folder / "plugins/rust_router/grid_router.so").read_text() == "compiled"
    assert [path.name for path in found.folder.parent.iterdir()] == [router_install.ROUTER_VERSION]
    assert "already" in install_router()["note"]
    assert remove_router()["installed"] is False


@pytest.mark.parametrize("wrong", [{"sha256": "0" * 64}, {"size": 3}])
def test_an_unknown_file_is_not_installed(release, monkeypatch, _isolated_kiassist_home, wrong):
    monkeypatch.setattr(router_install, "_ROUTER", _served(release / "router.zip", **wrong))
    with pytest.raises(KiCadError, match="not the file that KiAssist knows"):
        install_router()
    assert not list((_isolated_kiassist_home / "router").iterdir())


def test_a_path_out_of_the_archive(tmp_path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("../outside.txt", "")
    with pytest.raises(KiCadError, match="unsafe path"):
        router_install._unpack(archive, tmp_path / "inside")
    assert not (tmp_path / "outside.txt").exists()


def test_a_computer_it_is_not_made_for(monkeypatch):
    monkeypatch.setattr(router_install, "_PLATFORMS", {})
    with pytest.raises(KiCadError, match="not made for this computer"):
        install_router()


def test_every_platform_is_pinned():
    for download, _part in [*router_install._PLATFORMS.values(), (router_install._ROUTER, "")]:
        assert download.url.startswith("https://github.com/") and len(download.sha256) == 64 and download.size > 1e7
    packages: List[str] = [line for line in router_install._PACKAGES.splitlines() if "==" in line]
    assert [name.split("==")[0] for name in packages] == ["numpy", "scipy", "shapely"]
