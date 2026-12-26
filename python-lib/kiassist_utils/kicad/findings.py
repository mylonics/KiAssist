"""What a design review found, and what the user decided about it.

A finding names its evidence, so that the user can check it without trusting
the reviewer.  A review also says what it did not check: silence must not look
like approval.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from ..config_store import project_store

logger = logging.getLogger(__name__)

SEVERITIES = ("error", "warning", "note")


@dataclass(frozen=True)
class Finding:
    """One thing that may be wrong with a design."""

    rule: str  #: short name of the check, such as ``"i2c-pull-ups"``
    severity: str  #: one of :data:`SEVERITIES`
    message: str  #: what is wrong, in one sentence
    #: Facts from the design or a datasheet that show it.
    evidence: Tuple[str, ...] = ()
    references: Tuple[str, ...] = ()
    nets: Tuple[str, ...] = ()
    #: What would solve it, as something to ask the assistant for.
    fix: str = ""
    sheet: str = ""
    #: KiCad's ids, to select items that have no reference.
    ids: Tuple[str, ...] = ()
    source: str = "rules"  #: ``"rules"``, ``"requirements"``, ``"ERC"``, ``"DRC"`` or ``"review"``

    @property
    def id(self) -> str:
        """The same for the same problem in a later review.

        The message is left out, since it may hold a value that changed.
        """
        parts = [self.rule, *sorted(self.references), "", *sorted(self.nets)]
        if self.source in ("ERC", "DRC"):  # often several of a kind on one part
            parts += sorted(self.ids)
        elif self.source == "review":  # which says the same in other words each time
            parts += sorted(fact for fact in self.evidence if not fact.startswith("Datasheet"))
        elif not (self.references or self.nets):
            parts += [*sorted(self.ids), self.message]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "rule": self.rule, "severity": self.severity, "message": self.message,
            "evidence": list(self.evidence), "references": list(self.references), "nets": list(self.nets),
            "fix": self.fix, "sheet": self.sheet, "ids": list(self.ids), "source": self.source,
        }

    @classmethod
    def from_dict(cls, saved: Dict[str, Any]) -> "Finding":
        """Return what :meth:`to_dict` was made of."""
        return cls(**{
            name: tuple(value) if isinstance(value, list) else value for name, value in saved.items() if name != "id"
        })


@dataclass
class Report:
    """The outcome of a review."""

    findings: List[Finding] = field(default_factory=list)
    #: What was looked at, such as ``"I²C pull-ups: 2 buses"``.
    checked: List[str] = field(default_factory=list)
    #: What was not, and why: ``"Voltage rating of C3: no rating given"``.
    not_checked: List[str] = field(default_factory=list)

    def add(self, other: "Report") -> None:
        self.findings += other.findings
        self.checked += other.checked
        self.not_checked += other.not_checked

    def sorted_findings(self) -> List[Finding]:
        """Return each finding once, the worst first."""
        unique = {finding.id: finding for finding in reversed(self.findings)}
        return sorted(
            unique.values(),
            key=lambda f: (SEVERITIES.index(f.severity) if f.severity in SEVERITIES else 1, f.rule, f.references, f.nets),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "findings": [finding.to_dict() for finding in self.sorted_findings()],
            "checked": self.checked,
            "not_checked": self.not_checked,
        }


class Dismissals:
    """Findings the user dismissed, with the reason, kept with the project."""

    def __init__(self, project_dir: str | os.PathLike) -> None:
        self._file = Path(project_dir) / ".kiassist" / "review.json"
        self._lock = threading.Lock()

    def all(self) -> Dict[str, Dict[str, str]]:
        """Return the reason, message and date of each, by finding id."""
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))["dismissed"]
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Could not read %s: %s", self._file, exc)
            return {}
        return found if isinstance(found, dict) else {}

    def dismiss(self, finding_id: str, message: str, reason: str) -> None:
        with self._lock:
            found = self.all()
            found[finding_id] = {
                "reason": reason.strip(), "message": message,
                "date": datetime.now(timezone.utc).date().isoformat(),
            }
            self._write(found)

    def restore(self, finding_id: str) -> None:
        with self._lock:
            found = self.all()
            if found.pop(finding_id, None) is not None:
                self._write(found)

    def split(self, findings: Iterable[Finding]) -> Tuple[List[Finding], List[Dict[str, Any]]]:
        """Return the findings that still count, and the dismissed ones."""
        known = self.all()
        open_, dismissed = [], []
        for finding in findings:
            if finding.id in known:
                dismissed.append({**finding.to_dict(), "reason": known[finding.id].get("reason", "")})
            else:
                open_.append(finding)
        return open_, dismissed

    def _write(self, dismissed: Dict[str, Dict[str, str]]) -> None:
        project_store(self._file.parent.parent)
        fresh = self._file.with_suffix(".tmp")
        fresh.write_text(json.dumps({"dismissed": dismissed}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(fresh, self._file)
