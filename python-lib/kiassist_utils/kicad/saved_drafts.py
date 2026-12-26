"""Placed drafts on disk, so that they can be looked at and undone after a restart.

Each is one file in KiAssist's own folder.  It holds the design's files before
and after, which is what taking a change back needs, and the pictures.
"""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from ..config_store import kiassist_home
from .board_rules import RuleSet
from .changeset import ChangeSet, Item
from .checks import Issue
from .design_setup import DesignSetup
from .findings import Finding
from .pictures import Picture

logger = logging.getLogger(__name__)

#: More than this are not kept, the oldest go first.
_KEPT = 60
_VERSION = 1


def _folder() -> Path:
    return kiassist_home() / "drafts"


def _file(draft_id: str) -> Optional[Path]:
    return _folder() / f"{draft_id}.zip" if re.fullmatch(r"d[0-9a-f]+", draft_id) else None


# ----------------------------------------------------------------- pieces


def _item(item: Item) -> Dict[str, str]:
    from kipy.util.proto import pack_any

    return {"sheet": item.sheet, "item": pack_any(item.wrapper.proto).SerializeToString().hex()}


def _item_from(saved: Dict[str, str], is_board: bool) -> Item:
    from google.protobuf.any_pb2 import Any as AnyMessage

    if is_board:
        from kipy.board_types import unwrap
    else:
        from kipy.schematic_types import unwrap
    return Item(saved["sheet"], unwrap(AnyMessage.FromString(bytes.fromhex(saved["item"]))))


def _issue(issue: Issue) -> Dict[str, Any]:
    kind, about = issue.key
    return {**vars(issue), "key": [kind, sorted(about)]}


def _issue_from(saved: Dict[str, Any]) -> Issue:
    kind, about = saved["key"]
    return Issue(**{**saved, "items": tuple(saved["items"]), "ids": tuple(saved["ids"]), "key": (kind, frozenset(about))})


# ------------------------------------------------------------------ files


def save(draft: Any) -> None:
    """Keep *draft*, which was placed or undone.  A failure is only logged."""
    file = _file(draft.id)
    if file is None:
        return
    changes = draft.changes
    saved = {
        "version": _VERSION, "id": draft.id, "state": draft.state,
        "root": str(draft.design.root), "project": str(draft.design.project or ""), "sheet_file": draft.design.sheet_file,
        "sentences": draft.sentences, "notes": draft.notes, "asides": draft.asides, "left_out": draft.left_out, "only_nets": draft.only_nets,
        "nets": [[*pin, *nets] for pin, nets in draft.nets.items()],
        "new_issues": [_issue(issue) for issue in draft.new_issues],
        "fixed_issues": [_issue(issue) for issue in draft.fixed_issues],
        "usual_issues": [_issue(issue) for issue in draft.usual_issues],
        "design_issues": [finding.to_dict() for finding in draft.design_issues],
        "issue_count": draft.issue_count, "sync": bool(draft.sync),
        "waiting": [item.id for item in draft.waiting], "edits": draft.edits,
        "sheets": {key: list(sheet) for key, sheet in draft.sheets.items()},
        "created": [_item(item) for item in changes.created], "removed": [_item(item) for item in changes.removed],
        "updated": [[_item(before), _item(after)] for before, after in changes.updated],
        "placed": [_item(item) for item in draft.placed],
        "rules": [rules.to_dict() for rules in draft.rules] if draft.rules else None,
        "setup": [setup.to_dict() for setup in draft.setup] if draft.setup else None,
        "pictures": [
            {"title": p.title, "width": p.width, "height": p.height, "view": p.view, "marks": p.marks}
            for p in draft.pictures
        ],
    }
    try:
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("draft.json", json.dumps(saved, ensure_ascii=False))
            for number, picture in enumerate(draft.pictures):
                archive.writestr(f"pictures/{number}.png", picture.png, zipfile.ZIP_STORED)
            for when, files in (("before", draft.before), ("after", draft.after)):
                for name, text in files.items():
                    archive.writestr(f"{when}/{name}", text)
        file.parent.mkdir(parents=True, exist_ok=True)
        fresh = file.with_suffix(".new")
        fresh.write_bytes(content.getvalue())
        fresh.replace(file)
        for old in sorted(file.parent.glob("*.zip"), key=lambda path: path.stat().st_mtime, reverse=True)[_KEPT:]:
            old.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        logger.warning("Draft %s could not be kept: %s", draft.id, exc)


def load(draft_id: str) -> Optional[Any]:
    """Return a draft of an earlier session, or ``None``."""
    from .design import Design
    from .drafts import Draft, Sheet

    file = _file(draft_id)
    if file is None or not file.is_file():
        return None
    try:
        with zipfile.ZipFile(file) as archive:
            saved = json.loads(archive.read("draft.json"))
            if saved["version"] != _VERSION:
                return None
            files: Dict[str, Dict[str, bytes]] = {"before": {}, "after": {}}
            for name in archive.namelist():
                when, _, inner = name.partition("/")
                if when in files:
                    files[when][inner] = archive.read(name)
            pictures = [
                Picture(
                    entry["title"], archive.read(f"pictures/{number}.png"), entry["width"], entry["height"],
                    tuple(entry["view"]), tuple(tuple(mark) for mark in entry["marks"]),
                )
                for number, entry in enumerate(saved["pictures"])
            ]
        design = Design(Path(saved["root"]), Path(saved["project"]) if saved["project"] else None, saved["sheet_file"])

        def items(entries: Iterable[Dict[str, str]]) -> List[Item]:
            return [_item_from(entry, design.is_board) for entry in entries]

        created = items(saved["created"])
        # Those of an earlier version are the update alone, which leaves every new part at the corner.
        waiting = set(saved.get("waiting", [item.id for item in created if saved["sync"] and item.kind == "FootprintInstance"]))
        return Draft(
            id=saved["id"], design=design, sentences=saved["sentences"], notes=saved["notes"], asides=saved.get("asides", []),
            changes=ChangeSet(
                tuple(created), tuple(items(saved["removed"])),
                tuple(tuple(items(pair)) for pair in saved["updated"]),
            ),
            nets={(reference, pin): (old, new) for reference, pin, old, new in saved["nets"]},
            new_issues=[_issue_from(issue) for issue in saved["new_issues"]],
            fixed_issues=[_issue_from(issue) for issue in saved["fixed_issues"]],
            usual_issues=[_issue_from(issue) for issue in saved.get("usual_issues", ())],
            design_issues=[Finding.from_dict(finding) for finding in saved.get("design_issues", ())],
            issue_count=saved["issue_count"], sync=saved["sync"] or None,
            sheets={key: Sheet(*sheet) for key, sheet in saved["sheets"].items()}, pictures=pictures,
            before=files["before"], after=files["after"], placed=items(saved["placed"]),
            only_nets=saved["only_nets"], left_out=saved["left_out"], state=saved["state"],
            rules=tuple(RuleSet.from_dict(one) for one in saved["rules"]) if saved.get("rules") else None,
            setup=tuple(DesignSetup.from_dict(one) for one in saved["setup"]) if saved.get("setup") else None,
            waiting=[item for item in created if item.id in waiting], edits=saved.get("edits", []),
        )
    except (OSError, ValueError, KeyError, TypeError, AssertionError, zipfile.BadZipFile) as exc:
        logger.warning("Draft %s could not be read: %s", draft_id, exc)
        return None
