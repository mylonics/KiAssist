"""Net classes, smallest sizes and rules of a board."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad import board_rules, saved_drafts, session
from kiassist_utils.kicad.board_rules import RuleSet, apply_rules, merged_project, read_rules, rules_of
from kiassist_utils.kicad.design import find_design
from kiassist_utils.kicad.drafts import DraftStore, drafts
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import KiCadError, windowless

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def test_only_the_rules_of_the_project_change():
    before = {"meta": {"version": 3}, "text_variables": {"A": "Ω"}, "board": {"design_settings": {"rules": {"min_clearance": 0}, "defaults": 1}}}
    saved = {
        "meta": {"version": 9}, "net_settings": {"classes": [1]}, "erc": {},
        "board": {"design_settings": {"rules": {"min_clearance": 0.2}, "defaults": 2}},
    }
    merged = json.loads(merged_project(json.dumps(before).encode(), json.dumps(saved).encode()))
    assert merged == {
        **before, "net_settings": {"classes": [1]},
        "board": {"design_settings": {"rules": {"min_clearance": 0.2}, "defaults": 1}},
    }


def test_a_set_survives_a_file():
    rules = RuleSet((b"a", b"\xff"), (), (b"p",), b"\0m", b"(version 1)")
    assert RuleSet.from_dict(json.loads(json.dumps(rules.to_dict()))) == rules


@pytest.fixture
def board(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    return tmp_path / "kicad11" / "kicad11.kicad_pcb"


CHANGES = [
    {"action": "set_net_class", "name": "Power", "nets": ["GND"], "track_width": 0.5, "clearance": 0.25},
    {"action": "set_minimums", "track_width": 0.15, "hole": 0.3},
    {"action": "set_rule", "name": "far from the edge", "limits": {"edge_clearance": 1}, "layer": "outer",
     "condition": "A.NetClass == 'Power'", "severity": "warning"},
    {"action": "set_rule", "name": "no vias", "limits": {"disallow": ["vias"]}, "layer": "B.Cu"},
]


@pytest.mark.kicad
def test_from_draft_to_undo(board):
    project, custom = board.with_suffix(".kicad_pro"), board.with_suffix(".kicad_dru")
    was = {path.name: path.read_bytes() for path in board.parent.iterdir()}
    settings = json.loads(project.read_text(encoding="utf-8"))

    draft = drafts.make(str(board), CHANGES)
    assert draft.sentences[0] == "Add the net class Power for GND: track width 0.5 mm, clearance 0.25 mm"
    assert draft.sentences[2] == (
        "Add the rule far from the edge: edge clearance at least 1 mm where A.NetClass == 'Power' on outer layers"
    )
    assert not draft.changes and not draft.pictures
    assert {path.name: path.read_bytes() for path in board.parent.iterdir()} == was

    drafts.place(draft.id)
    now = json.loads(project.read_text(encoding="utf-8"))
    assert {**now, "net_settings": 0, "board": 0} == {**settings, "net_settings": 0, "board": 0}
    assert "far from the edge" in custom.read_text(encoding="utf-8")
    assert board.read_bytes() == was[board.name], "the board itself has nothing new"

    found = rules_of(find_design(str(board)))
    power = next(one for one in found["net_classes"] if one["name"] == "Power")
    assert (power["track_width"], power["clearance"], power["nets"]) == (0.5, 0.25, ["GND"])
    assert (found["minimums"]["track_width"], found["minimums"]["hole"]) == (0.15, 0.3)
    assert found["rules"] == [
        {"name": "far from the edge", "rule": '(rule "far from the edge" (layer outer) (condition "A.NetClass == \'Power\'") '
         "(constraint edge_clearance (min 1mm)) (severity warning))"},
        {"name": "no vias", "rule": '(rule "no vias" (layer "B.Cu") (constraint disallow via))'},
    ]

    # Also after a restart, when only the file of the draft is left.
    assert saved_drafts.load(draft.id).rules == draft.rules
    DraftStore().undo(draft.id)
    assert {path.name: path.read_bytes() for path in board.parent.iterdir()} == was


@pytest.mark.kicad
def test_the_rules_go_to_an_open_board_and_back(board):
    draft = drafts.make(str(board), CHANGES)
    with windowless(board) as kicad:
        there = kicad.get_board()
        apply_rules(there, *draft.rules)
        assert read_rules(there) == draft.rules[1]
        with pytest.raises(KiCadError, match="changed since this draft"):
            apply_rules(there, *draft.rules)
        apply_rules(there, *reversed(draft.rules))
        assert read_rules(there) == draft.rules[0]


@pytest.mark.kicad
def test_changing_and_removing(board):
    drafts.place(drafts.make(str(board), CHANGES).id)
    draft = drafts.make(str(board), [
        {"action": "set_net_class", "name": "Power", "track_width": 0.1},
        {"action": "remove_rule", "name": "no vias"},
        {"action": "set_rule", "name": "far from the edge", "limits": {"edge_clearance": 2}},
    ])
    assert draft.sentences == [
        "Change the net class Power: track width 0.1 mm", "Remove the rule no vias",
        "Change the rule far from the edge: edge clearance at least 2 mm",
    ]
    assert any("below the minimum of the board (0.15 mm)" in note for note in draft.notes)
    drafts.place(draft.id)
    drafts.place(drafts.make(str(board), [{"action": "remove_net_class", "name": "Power"}]).id)
    found = rules_of(find_design(str(board)))
    assert [one["name"] for one in found["net_classes"]] == ["Default"]
    assert [one["name"] for one in found["rules"]] == ["far from the edge"]


#: With things that KiCad's own API does not keep.
THEIRS = """(version 1)
# Mains, see the safety report (rule "not one")
(rule "mains"
\t(layer outer)   # both sides
\t(condition "A.NetClass == 'HV'")
\t(constraint clearance (min 6mm)))
(rule plain (constraint min_resolved_spokes 1))
"""


@pytest.mark.kicad
def test_the_rules_of_the_user_stay_as_they_wrote_them(board):
    custom = board.with_suffix(".kicad_dru")
    theirs = THEIRS.replace("   # both sides", "")
    custom.write_text(theirs, encoding="utf-8")
    first = drafts.make(str(board), [{"action": "set_rule", "name": "new", "limits": {"clearance": 0.3}}])
    drafts.place(first.id)
    assert custom.read_text(encoding="utf-8") == theirs + '\n(rule "new"\n\t(constraint clearance (min 0.3mm)))\n'
    assert [one["name"] for one in rules_of(find_design(str(board)))["rules"]] == ["mains", "plain", "new"]
    second = drafts.make(str(board), [
        {"action": "remove_rule", "name": "plain"}, {"action": "remove_rule", "name": "new"},
        {"action": "set_rule", "name": "mains", "limits": {"clearance": 8}},
    ])
    drafts.place(second.id)
    assert custom.read_text(encoding="utf-8") == (
        '(version 1)\n# Mains, see the safety report (rule "not one")\n(rule "mains"\n\t(constraint clearance (min 8mm)))\n'
    )
    drafts.undo(second.id)
    drafts.undo(first.id)
    assert custom.read_text(encoding="utf-8") == theirs


@pytest.mark.kicad
def test_every_limit_is_one_kicad_knows(board):
    limits = {name: {"max": 3} if name in board_rules._MOST else 1 for name in board_rules._LIMITS}
    limits["length"] = {"min": 10, "opt": 12.5, "max": 15}
    draft = drafts.make(str(board), [
        {"action": "set_rule", "name": name, "limits": {name: value}} for name, value in limits.items()
    ] + [{"action": "set_rule", "name": "none", "limits": {"disallow": list(board_rules._DISALLOW)}, "condition": "A.NetName == '/X'"}])
    assert "length at least 10 mm, best 12.5 mm, at most 15 mm" in " ".join(draft.sentences)
    assert b"(constraint length (min 10mm) (opt 12.5mm) (max 15mm))" in draft.after["kicad11.kicad_dru"]


@pytest.mark.kicad
def test_a_rule_counts_in_the_check(board):
    draft = drafts.make(str(board), [{"action": "set_net_class", "name": "Default", "clearance": 3}])
    assert any("Clearance violation" in str(issue) for issue in draft.new_issues)
    draft = drafts.make(str(board), [{"action": "set_rule", "name": "wide", "limits": {"clearance": 5}, "layer": "outer"}])
    assert any("rule 'wide'" in str(issue) for issue in draft.new_issues)


@pytest.mark.kicad
def test_the_limits_of_a_board_maker(board):
    draft = drafts.make(str(board), [{"action": "set_minimums", "board_maker": "JLCPCB"}])
    assert any("JLCPCB" in note and "Holes stay at 0.3 mm" in note for note in draft.notes)
    with pytest.raises(EditError, match="only knows the limits of JLCPCB"):
        drafts.make(str(board), [{"action": "set_minimums", "board_maker": "Eurocircuits"}])


@pytest.mark.kicad
@pytest.mark.parametrize("change, message", [
    ({"action": "set_net_class", "name": "Power"}, "Give the sizes"),
    ({"action": "set_net_class", "name": "Power", "nets": ["NOPE"]}, "NOPE"),
    ({"action": "set_net_class", "name": "Default", "nets": ["GND"]}, "Leave nets out"),
    ({"action": "set_net_class", "name": "P", "via_diameter": 0.4, "via_drill": 0.4}, "must be smaller"),
    ({"action": "set_net_class", "name": "P", "track_width": "wide"}, "must be a number"),
    ({"action": "remove_net_class", "name": "Default"}, "can not be removed"),
    ({"action": "remove_net_class", "name": "Power"}, "There are Default"),
    ({"action": "set_minimums"}, "Give a size"),
    ({"action": "set_rule", "name": "r", "limits": {}}, "limits must be"),
    ({"action": "set_rule", "name": "r", "limits": {"height": 1}}, "no limit 'height'"),
    ({"action": "set_rule", "name": "r", "limits": {"disallow": ["cats"]}}, "no 'cats'"),
    ({"action": "set_rule", "name": "r", "limits": {"length": {"min": 5, "max": 2}}}, "min must not be above"),
    ({"action": "set_rule", "name": "r", "limits": {"clearance": 1}, "condition": "A.NetClass = = 'x'"}, "does not understand"),
    ({"action": "set_rule", "name": "r", "limits": {"clearance": 1}, "layer": "F.Paste.2"}, "no layer"),
    ({"action": "remove_rule", "name": "r"}, "There are none"),
])
def test_what_an_edit_can_not_say(board, change, message):
    with pytest.raises(EditError, match=message):
        drafts.make(str(board), [change])


@pytest.mark.kicad
def test_files_are_left_alone_while_kicad_has_the_project(board, monkeypatch):
    draft = drafts.make(str(board), CHANGES[:1])
    monkeypatch.setattr(session, "has_project_open", lambda project: True)
    with pytest.raises(KiCadError, match="keeps its rules in memory"):
        drafts.place(draft.id)
    monkeypatch.undo()
    drafts.place(draft.id)
    monkeypatch.setattr(session, "has_project_open", lambda project: True)
    with pytest.raises(KiCadError, match="keeps its rules in memory"):
        drafts.undo(draft.id)
