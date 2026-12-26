"""Tests for the check before an order and the files to order a board with."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import zipfile
from datetime import date
from pathlib import Path

import pytest

from kiassist_utils.kicad import fabrication, order_check
from kiassist_utils.kicad.bom import Offer, bill_of_materials
from kiassist_utils.kicad.circuit import Circuit, Part, Place
from kiassist_utils.kicad.design import Design
from kiassist_utils.kicad.fabrication import NotReady, PackageOptions, make_package
from kiassist_utils.kicad.order_check import STANDARD_LIMITS, Content, Gate, GateItem, check_for_order
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.validation import CheckReport, Violation

FIXTURES = Path(__file__).parent / "fixtures"
READY = FIXTURES / "ready"
LIMITS = STANDARD_LIMITS[2]


def violation(code: str, severity: str = "error", message: str = "Something is wrong", ids=("a",), group="violations"):
    return Violation(group, code, severity, message, ("Pad 1 of R1",), ids)


# --------------------------------------------------------------- the check


def test_layers_of_old_and_current_files():
    current = '\n\t(layers\n\t\t(0 "F.Cu" signal "Top")\n\t\t(4 "In1.Cu" power)\n\t\t(2 "B.Cu" signal)\n\t)\n\t(setup'
    old = "(kicad_pcb\n  (layers\n    (0 F.Cu signal)\n    (31 B.Cu signal)\n    (36 B.SilkS user)\n  )\n\n  (setup"
    assert order_check.layers_of(current) == {0: "F.Cu", 4: "In1.Cu", 2: "B.Cu"}
    assert order_check.layers_of(old) == {0: "F.Cu", 31: "B.Cu", 36: "B.SilkS"}
    assert order_check.copper_layers(order_check.layers_of(old)) == ["F.Cu", "B.Cu"]


def test_an_acceptance_counts_only_for_what_was_seen():
    first, = order_check._violation_items("drc", "Design rules check", [violation("clearance")])
    again, = order_check._violation_items("drc", "Design rules check", [violation("clearance")])
    other, = order_check._violation_items("drc", "Design rules check", [violation("clearance", ids=("b",))])
    assert first.status == "blocker" and first.id.startswith("drc-clearance-")
    assert first == again and first.id != other.id


def test_errors_and_warnings_are_apart():
    found = [
        violation("clearance", message="Clearance violation (clearance 0.2 mm; actual 0.1 mm)"),
        violation("clearance", message="Clearance violation (clearance 0.2 mm; actual 0.15 mm)"),
        violation("silk_overlap", "warning"), violation("track_dangling", "warning"),
    ]
    error, warnings = order_check._violation_items("drc", "Design rules check", found)
    assert (error.status, error.message) == ("blocker", "Design rules check: Clearance violation (2 times).")
    assert "actual 0.15 mm" in error.evidence[1]
    assert (warnings.status, warnings.message) == ("warning", "Design rules check: 2 warnings.")
    fine, _ = order_check._violation_items("drc", "Design rules check", found[2:])
    assert fine.status == "ok"


def test_a_board_that_does_not_match_its_schematic():
    # KiCad calls all of them warnings.
    items = order_check._parity_items([
        violation("net_conflict", "warning"), violation("footprint_symbol_field_mismatch", "warning"),
    ])
    assert [item.status for item in items] == ["blocker", "warning"]
    assert order_check._parity_items([])[0].status == "ok"


@pytest.mark.parametrize("width, height, status", [
    ("18.0000 mm", "15.0000 mm", "ok"), ("1000.0000 mm", "300.0000 mm", "ok"),
    ("2.5000 mm", "40.0000 mm", "blocker"), ("700.0000 mm", "900.0000 mm", "blocker"),
])
def test_size_of_the_board(width, height, status):
    statistics = {"board": {"has_outline": True, "width": width, "height": height}}
    assert order_check._outline_item(statistics, CheckReport([], {}), LIMITS).status == status


def test_holes_a_maker_cannot_drill():
    def hole(x, y, plated, count=1):
        return {"count": count, "x_size": f"{x:.4f} mm", "y_size": f"{y:.4f} mm", "plated": plated}

    statistics = {"vias": {"through": 4, "blind": 2, "buried": 0, "micro": 0}, "drill_holes": [
        hole(0.3, 0.3, True), hole(0.45, 0.45, False, 2), hole(0.6, 0.6, False),
        hole(1.2, 0.4, True), hole(1.5, 0.6, True),
    ]}
    bare, slot, vias = order_check._hole_items(statistics, LIMITS)
    assert bare.evidence == ("2 × 0.45 mm",) and slot.evidence == ("1 × 0.4 × 1.2 mm",)
    assert vias.message.endswith("cannot have: 2.")
    assert {item.status for item in (bare, slot, vias)} == {"blocker"}


def test_what_the_user_switched_off_is_named():
    report = CheckReport([], {"missing_courtyard": "Footprint has no courtyard", "silk_overlap": "Silkscreen overlap"})
    off, excluded = order_check._left_out(report, "design", ["one", "two"])
    assert "Silkscreen overlap" in off and "courtyard" not in off
    assert excluded.startswith("2 findings")
    assert order_check._left_out(CheckReport([], {}), "design", []) == []


def test_boards_the_limits_are_not_for():
    stackup = '(layer "F.Cu"\n(type "copper")\n(thickness 0.07)\n)'
    said = order_check._beyond_the_limits(stackup, 6, LIMITS)
    assert "6 copper layers" in said[0] and "70 µm" in said[1]
    assert order_check._beyond_the_limits(stackup.replace("0.07", "0.035"), 4, LIMITS) == []


def test_parts_that_cannot_be_bought():
    numbered = {"MPN": "RC0603FR-0710KL", "LCSC": "C98220"}
    circuit = Circuit([Part("R1", value="10k", fields=numbered), Part("R2", value="1k")])
    (unknown,), not_checked = order_check._part_items(circuit, None)
    assert unknown.status == "warning" and unknown.evidence == ("R2 (1k)",)
    assert "not looked up" in not_checked[0]

    circuit = Circuit([Part("R1", value="10k", fields=numbered)])
    bom = bill_of_materials(circuit, 10)
    bom.has_offers, bom.lines[0].status = True, "found"
    bom.lines[0].offer = Offer("C98220", "RC0603FR-0710KL", stock=9, prices=((1, 0.01),))
    (short,), not_checked = order_check._part_items(circuit, bom)
    assert short.message == "Parts that are not in stock for 10 boards: 1." and "9 in stock" in short.evidence[0]
    assert not_checked == []
    bom.lines[0].offer = Offer("C98220", "RC0603FR-0710KL", stock=10, prices=((1, 0.01),))
    (fine,), _ = order_check._part_items(circuit, bom)
    assert (fine.status, fine.message) == ("ok", "Every part has a part number and is in stock.")
    # Prices for another version of the design say nothing about this one.
    _, not_checked = order_check._part_items(Circuit([Part("R1", fields={"MPN": "X"})]), bom)
    twice = Part("R1", fields={"MPN": "X"}, places=(Place("/", 10, 10), Place("/", 20, 10)))
    [shared], _ = order_check._part_items(Circuit([twice]), None)
    assert (shared.status, shared.evidence) == ("blocker", ("R1: 2 parts",))
    assert "another version" in not_checked[0]


# --------------------------------------------------------------- the package


def gate(*items: GateItem) -> Gate:
    return Gate("ready", "hash", list(items), [], LIMITS, "11.0.0", "2026-01-01T00:00:00+00:00")


def test_everything_in_the_way_needs_a_reason():
    checked = gate(GateItem("drc-1", "blocker", "Too close."), GateItem("drc-2", "warning", "Odd."))
    with pytest.raises(NotReady, match=r"Too close\. \[drc-1\]") as refused:
        fabrication._accepted(checked, {"drc-0": "an earlier one"})
    assert refused.value.gate is checked and "drc-2" not in str(refused.value)
    with pytest.raises(KiCadError, match="Say why"):
        fabrication._accepted(checked, {"drc-1": " "})
    assert fabrication._accepted(checked, {"drc-1": "Tested on the last board", "drc-0": "x"}) == [
        {"id": "drc-1", "message": "Too close.", "reason": "Tested on the last board"},
    ]


def test_the_folder_stays_in_the_project(tmp_path):
    board = Design(tmp_path / "a" / "a.kicad_pcb")
    board.folder.mkdir()
    assert fabrication._target(board, None) == (tmp_path / "a" / "fabrication").resolve()
    for outside in ("..", tmp_path / "b", "x/../../b"):
        with pytest.raises(KiCadError, match="inside"):
            fabrication._target(board, outside)


@pytest.mark.parametrize("written, revision", [
    ('(title_block (rev "2.1"))', "2.1"), ("(title_block (rev 3))", "3"), ('(rev "${REV}")', "B"),
    ('(rev "${NO}")', ""), ("", ""),
])
def test_revision(written, revision, tmp_path):
    files = {"a.kicad_pcb": written.encode()}
    settings = {"a.kicad_pro": b'{"text_variables": {"REV": "B"}}'}
    assert fabrication._revision(Content(Design(tmp_path / "a.kicad_pcb"), files, settings=settings)) == revision


OUTLINE = "%FSLAX46Y46*%\n%MOMM*%\nX100000000Y-110000000D02*\nX110000000Y-96000000D01*\nM02*\n"


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "gerbers"
    folder.mkdir()
    (folder / "a-Edge_Cuts.gm1").write_text(OUTLINE)
    (folder / "a-NPTH.drl").write_text("M48\n%\nM30\n")
    statistics = {
        "board": {"has_outline": True, "width": "10.0000 mm", "height": "14.0000 mm"}, "drill_holes": [{"count": 2}],
    }
    return fabrication._Work(Path("kicad-cli"), tmp_path / "a.kicad_pcb", "", tmp_path, statistics)


def drill(work, *lines):
    folder = work.folder / "gerbers"
    (folder / "a-PTH.drl").write_text("\n".join(["M48", "T1C0.300", "%", "T1", *lines, "M30"]) + "\n")
    fabrication._check_holes(work, folder)
    return sorted(path.name for path in folder.glob("*.drl"))


def test_drill_files(work):
    assert drill(work, "X102.0Y-100.0", "X104.0Y-100.5G85X105.0Y-100.5") == ["a-PTH.drl"] and not work.notes
    drill(work, "X102.0Y-100.0")
    assert "2 holes on the board, and the drill files have 1" in work.notes.pop()
    drill(work, "X102.0Y-100.0", "X90.0Y-100.0")
    assert work.notes == ["1 hole outside the outline of the board."]


def test_drill_files_that_are_wrong(work):
    with pytest.raises(KiCadError, match="empty"):
        drill(work)
    with pytest.raises(KiCadError, match="not on the board"):
        drill(work, "X2.0Y-10.0", "X4.0Y-10.0")  # from another origin


def test_board_without_holes(work):
    work.statistics["drill_holes"] = []
    assert drill(work) == [] and "no holes" in work.notes[0]


def test_a_missing_layer_is_noticed(work):
    folder = work.folder / "gerbers"
    (folder / "a-F_Cu.gtl").write_text("X1Y1D03*\nM02*\n")
    entries = [
        {"FileFunction": "Copper,L1,Top", "Path": "a-F_Cu.gtl"}, {"FileFunction": "Profile", "Path": "a-Edge_Cuts.gm1"},
    ]
    job = {"FilesAttributes": entries, "GeneralSpecs": {"Size": {"X": 10.05, "Y": 14.05}}}
    (folder / "a-job.gbrjob").write_text(json.dumps(job))
    fabrication._check_gerbers(work, folder, ["F.Cu", "B.Cu"], ["F.Cu", "Edge.Cuts"])
    with pytest.raises(KiCadError, match=r"no Gerber file of B\.Cu"):
        fabrication._check_gerbers(work, folder, ["F.Cu", "B.Cu"], ["F.Cu", "B.Cu", "Edge.Cuts"])
    work.statistics["board"]["width"] = "20.0000 mm"
    with pytest.raises(KiCadError, match="measures 10.05 × 14.05 mm"):
        fabrication._check_gerbers(work, folder, ["F.Cu", "B.Cu"], ["F.Cu", "Edge.Cuts"])


def test_layers_ticked_in_the_plot_dialog(work):
    layers = {0: "F.Cu", 1: "F.Mask", 2: "B.Cu", 35: "F.Fab", 39: "User.1"}
    work.text = "(layerselection 0x00000000_00000000_00000080_00000007)"
    assert fabrication._chosen_layers(work, layers) == ["User.1"]


# --------------------------------------------------------------- with KiCad


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monkeypatch.setattr(order_check, "_answers", type(order_check._answers)())
    shutil.copytree(READY, tmp_path / "ready")
    return tmp_path / "ready"


def content_of(folder: Path):
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}


@pytest.mark.kicad
def test_order_a_board(ready):
    before = content_of(ready)
    checked = check_for_order(ready / "ready.kicad_pro")
    assert checked.ready and not checked.warnings, checked.to_dict()
    assert {item.id.rpartition("-")[0] for item in checked.items} == {
        "erc", "drc", "unrouted", "schematic", "outline", "limits", "parts",
    }
    assert "Smallest hole 0.3 mm, limit 0.15 mm" in next(i for i in checked.items if i.id.startswith("limits")).evidence

    made = make_package(ready / "ready.kicad_pcb")
    assert made.folder == ready.resolve() / "fabrication" / f"ready_rev-A-1_{date.today().isoformat()}"
    assert content_of(ready) == before  # nothing changed, and nothing left behind
    names = {path.relative_to(made.folder).as_posix() for path in made.folder.rglob("*") if path.is_file()}
    assert names == {file.name for file in made.files} >= {
        "gerbers/ready-F_Cu.gtl", "gerbers/ready-B_Cu.gbl", "gerbers/ready-Edge_Cuts.gm1", "gerbers/ready-PTH.drl",
        "ready_gerbers.zip", "ready_positions.csv", "ready_bom.csv", "ready_assembly-front.pdf", "ready.step",
        "manifest.json", "ready_first-tests.md",
    }
    assert "Look at the board" in (made.folder / "ready_first-tests.md").read_text(encoding="utf-8")
    with zipfile.ZipFile(made.folder / "ready_gerbers.zip") as archive:
        zipped = {f"gerbers/{name}" for name in archive.namelist()}
    assert zipped == {name for name in names if name.startswith("gerbers/")}

    manifest = json.loads((made.folder / "manifest.json").read_text(encoding="utf-8"))
    for file in manifest["files"]:
        assert hashlib.sha256((made.folder / file["name"]).read_bytes()).hexdigest() == file["sha256"]
    assert manifest["revision"] == "A 1" and manifest["accepted"] == [] and manifest["check"]["ready"]
    assert manifest["design"]["files"]["ready.kicad_pcb"] == hashlib.sha256(before["ready.kicad_pcb"]).hexdigest()
    assert str(ready) not in json.dumps(manifest)

    first = content_of(made.folder)
    again = make_package(ready / "ready.kicad_sch", options=PackageOptions(jlcpcb=True, step=False, drawing=False))
    assert again.folder.name == f"{made.folder.name}_2" and content_of(made.folder) == first
    with (again.folder / "ready_positions_jlcpcb.csv").open(newline="") as file:
        rows = list(csv.reader(file))
    assert rows[0] == ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
    assert [(row[0], row[3]) for row in rows[1:]] == [("R1", "Top"), ("R2", "Top")]
    # Two resistors have no direction, so there is nothing to look at.
    assert not list(again.folder.glob("*check-placement*")) and any("middle of the part" in s for s in again.settings)
    assert '"R1,R2",R_0603_1608Metric,C98220' in (again.folder / "ready_bom_jlcpcb.csv").read_text()


@pytest.mark.kicad
def test_a_board_that_is_not_ready(ready):
    board = ready / "ready.kicad_pcb"
    text = board.read_text()
    text = re.sub(r"\(gr_rect\s+\(start 100 96\)\s+\(end 110 110\)", "(gr_line (start 100 96) (end 110 110)", text)
    text = re.sub(r'\t\(gr_line (.*?)\(fill no\)', r"\t(gr_line \1", text, flags=re.DOTALL)
    text = re.sub(r"\(width 0\.25\)(\s*\(layer \"B\.Cu\"\))", r"(width 0.08)\1", text)
    cut = re.search(r'\t\(segment\s+\(start 108 100\).*?\n(?=\t\(|\))', text, re.DOTALL)
    board.write_text(text.replace(cut[0], ""))
    project = json.loads((ready / "ready.kicad_pro").read_text())
    project["board"]["design_settings"]["rule_severities"].update(unconnected_items="ignore", invalid_outline="ignore")
    (ready / "ready.kicad_pro").write_text(json.dumps(project))

    checked = check_for_order(board)
    names = {item.id.rpartition("-")[0]: item for item in checked.blockers}
    # Two of them although the project has these checks switched off.
    assert {"outline", "unrouted", "limits-track"} <= names.keys(), checked.to_dict()
    assert "actual 0.0800 mm" in names["limits-track"].evidence[0]
    with pytest.raises(NotReady) as refused:
        make_package(board)
    assert names["unrouted"].id in str(refused.value) and not (ready / "fabrication").exists()

    reasons = {item.id: f"Reason {number}" for number, item in enumerate(checked.blockers)}
    made = make_package(board, "out/orders", PackageOptions(accepted=reasons, step=False, drawing=False))
    assert made.folder.parent == ready.resolve() / "out" / "orders"
    manifest = json.loads((made.folder / "manifest.json").read_text(encoding="utf-8"))
    assert {entry["id"]: entry["reason"] for entry in manifest["accepted"]} == reasons


@pytest.mark.kicad
def test_changes_that_are_not_saved(ready, tmp_path, monkeypatch):
    """The files are of the board as the user sees it, and nothing is kept when it changes meanwhile."""
    board = ready / "ready.kicad_pcb"
    now = board.read_text().replace("(start 100 96)", "(start 98 96)")
    copy = tmp_path / "copy"
    shutil.copytree(ready, copy)
    (copy / board.name).write_text(now)
    monkeypatch.setattr(
        order_check, "read_current", lambda design: {design.root.name: now.encode()} if design.is_board else {},
    )
    monkeypatch.setattr(fabrication, "current_board", lambda path: copy / board.name)
    options = PackageOptions(step=False, drawing=False)
    made = make_package(board, options=options)
    job = json.loads((made.folder / "gerbers" / "ready-job.gbrjob").read_text())
    assert job["GeneralSpecs"]["Size"]["X"] == pytest.approx(12, abs=0.1)

    def saves_rules(*_):
        board.with_suffix(".kicad_dru").write_text("(version 1)")

    monkeypatch.setattr(fabrication, "_make_parts_list", saves_rules)
    with pytest.raises(KiCadError, match="was changed while"):
        make_package(board, options=options)
    assert [path.name for path in (ready / "fabrication").iterdir()] == [made.folder.name]


@pytest.mark.kicad
def test_a_board_without_a_schematic(ready):
    (ready / "ready.kicad_sch").unlink()
    checked = check_for_order(ready / "ready.kicad_pcb")
    assert checked.ready
    assert any(text.startswith("The schematic, because there is none") for text in checked.not_checked)
    made = make_package(ready / "ready.kicad_pcb", options=PackageOptions(step=False, drawing=False))
    assert any("no parts list" in note for note in made.notes)


def test_a_project_without_a_board(tmp_path):
    shutil.copy(READY / "ready.kicad_sch", tmp_path)
    with pytest.raises(KiCadError, match="no board yet"):
        check_for_order(tmp_path / "ready.kicad_sch")
