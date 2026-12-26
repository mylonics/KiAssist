"""KiCad design validation: ERC, DRC, and pure-Python schematic lint.

This module provides the "compile → error → fix" feedback loop that the
KiAssist agent uses after every write tool.  Two tiers of validation are
exposed:

1. **Structural lint** (:func:`schematic_lint`) — pure Python, no external
   tools required.  Re-parses the file, then checks for the most common
   classes of error an LLM produces:

   * Round-trip failure (the file we just wrote can no longer be parsed)
   * Duplicate reference designators
   * Symbols with placeholder reference (``"R?"``, ``"U?"``)
   * Symbols missing a value or footprint
   * Power symbols (lib_id startswith ``"power:"``) without a global label
     within reasonable proximity (heuristic only)

   Always available; should be called after every schematic write.

2. **Authoritative ERC/DRC** (:func:`run_sch_erc`, :func:`run_pcb_drc`) —
   shells out to ``kicad-cli`` when available.  Returns a
   :class:`ValidationReport` with the violations, grouped by their kind.
   When KiCad is not installed the functions return a report with
   ``available=False`` so callers (and the LLM) know to fall back.

All functions return JSON-serialisable dicts so they can be fed straight
back into the agent's conversation as tool results.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .kicad.check_hints import HINTS
from .kicad.cli import find_kicad_cli, run_kicad_cli

logger = logging.getLogger(__name__)

#: How many findings of each severity are shown when there are many.  Every kind has at least one of them.
_SHOWN = {"error": 40, "warning": 20, "info": 5}
_PARTS_NAMED = 12
#: KiCad names a part in what it says about a symbol, footprint or pad.
_PART = re.compile(r"(?:\bSymbol|\bFootprint|\] of|\bpad of|\bof) ([^\s\[\]';,]+)")


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------


@dataclass
class ValidationIssue:
    """A single validation finding."""

    severity: str  # "error" | "warning" | "info"
    code: str  # short machine identifier, e.g. "duplicate_reference"
    message: str
    location: Optional[str] = None  # file/line/coord hint; free-form text

    @property
    def parts(self) -> List[str]:
        """The parts that the location names, each once."""
        return list(dict.fromkeys(_PART.findall(self.location or "")))


@dataclass
class ValidationReport:
    """Structured validation result, designed for LLM consumption."""

    tool: str  # "schematic_lint" | "kicad-cli sch erc" | ...
    available: bool = True  # False if the underlying tool isn't installed
    success: bool = True  # True iff no errors (warnings allowed)
    issues: List[ValidationIssue] = field(default_factory=list)
    summary: str = ""

    def add(
        self,
        severity: str,
        code: str,
        message: str,
        location: Optional[str] = None,
    ) -> None:
        self.issues.append(
            ValidationIssue(
                severity=severity, code=code, message=message, location=location
            )
        )
        if severity == "error":
            self.success = False

    def to_dict(self, only: str = "") -> Dict[str, Any]:
        """Return the findings by kind, errors and rare ones first.

        A large design has thousands, so each kind shows some.  All of them come for the kind or part in *only*.
        """
        issues = [issue for issue in self.issues if not only or only == issue.code or only in issue.parts]
        by_kind: Dict[tuple[str, str], List[ValidationIssue]] = {}
        for issue in issues:
            by_kind.setdefault((issue.severity, issue.code), []).append(issue)
        kinds: List[Dict[str, Any]] = []
        for severity, room in _SHOWN.items():
            found = sorted(((code, some) for (kind, code), some in by_kind.items() if kind == severity), key=lambda one: len(one[1]))
            shares = [len(some) for _, some in found] if only else _shares([len(some) for _, some in found], room)
            kinds += [_kind(severity, code, some, share) for (code, some), share in zip(found, shares)]
        report = {
            "tool": self.tool,
            "available": self.available,
            "success": self.success,
            "error_count": sum(1 for i in self.issues if i.severity == "error"),
            "warning_count": sum(1 for i in self.issues if i.severity == "warning"),
            "summary": self.summary or self._auto_summary(),
            "kinds": kinds,
        }
        if only and not issues:
            codes = ", ".join(dict.fromkeys(issue.code for issue in self.issues)) or "nothing"
            report["note"] = f"Nothing was found of the kind {only!r} or about a part {only!r}. There is: {codes}."
        elif any("not_shown" in kind for kind in kinds):
            report["note"] = "For all findings of one kind or about one part call this again with only, such as 'pin_to_pin' or 'U3'."
        return report

    def _auto_summary(self) -> str:
        if not self.available:
            return f"{self.tool}: KiCad is not installed"
        e = sum(1 for i in self.issues if i.severity == "error")
        w = sum(1 for i in self.issues if i.severity == "warning")
        if e == 0 and w == 0:
            return f"{self.tool}: no issues"
        return f"{self.tool}: {e} error(s), {w} warning(s)"


def _shares(counts: Sequence[int], room: int) -> List[int]:
    """Say how many of each kind to show, so that small kinds are complete.  *counts* go up."""
    shares = []
    for number, count in enumerate(counts):
        share = min(count, max(1, room // (len(counts) - number)))
        shares.append(share)
        room -= share
    return shares


def _kind(severity: str, code: str, issues: Sequence[ValidationIssue], shown: int) -> Dict[str, Any]:
    messages = list(dict.fromkeys(issue.message for issue in issues))
    entry: Dict[str, Any] = {"code": code, "severity": severity, "count": len(issues)}
    if len(messages) == 1:
        entry["message"] = messages[0]
    if code in HINTS:
        entry["hint"] = HINTS[code]
    if shown < len(issues):
        # Those that say something new first.
        seen: Counter[str] = Counter()
        turns = []
        for issue in issues:
            turns.append(seen[issue.message])
            seen[issue.message] += 1
        issues = [issue for _, issue in sorted(zip(turns, issues), key=lambda one: one[0])]
        entry["not_shown"] = len(issues) - shown
        if parts := _most_named(issues):
            entry["parts"] = parts
    entry["findings"] = [
        ": ".join(filter(None, ("" if len(messages) == 1 else issue.message, issue.location))) or issue.message
        for issue in issues[:shown]
    ]
    return entry


def _most_named(issues: Iterable[ValidationIssue]) -> str:
    named = Counter(part for issue in issues for part in issue.parts)
    shown = [f"{part} ({count})" if count > 1 else part for part, count in named.most_common(_PARTS_NAMED)]
    more = f" and {len(named) - len(shown)} more" if len(named) > len(shown) else ""
    return ", ".join(shown) + more


# ---------------------------------------------------------------------------
# Tier 1: Pure-Python schematic lint
# ---------------------------------------------------------------------------


def schematic_lint(path: str | os.PathLike) -> ValidationReport:
    """Run pure-Python sanity checks on a ``.kicad_sch`` file.

    Always available — does not require KiCad or ``kicad-cli``.  Use this
    after every schematic mutation to catch the cheap-to-detect mistakes
    LLMs commonly make.
    """
    report = ValidationReport(tool="schematic_lint")
    p = Path(path)

    if not p.exists():
        report.add("error", "file_not_found", f"Schematic not found: {p}")
        return report

    # Round-trip: re-parse what we just wrote.
    try:
        from .kicad_parser.schematic import Schematic

        sch = Schematic.load(p)
    except Exception as exc:  # noqa: BLE001
        report.add(
            "error",
            "parse_error",
            f"Schematic does not parse cleanly: {exc}",
            location=str(p),
        )
        return report

    # Duplicate reference designators (excluding placeholders ending in '?').
    seen: Dict[str, int] = {}
    for sym in sch.symbols:
        ref = sym.reference
        if not ref or ref.endswith("?"):
            continue
        seen[ref] = seen.get(ref, 0) + 1
    for ref, count in seen.items():
        if count > 1:
            report.add(
                "error",
                "duplicate_reference",
                f"Reference '{ref}' is used {count} times",
            )

    # Placeholder references — symbols left with R?, U? etc. should be
    # annotated before the design is considered complete.
    placeholder = [s.reference for s in sch.symbols if s.reference.endswith("?")]
    if placeholder:
        report.add(
            "warning",
            "unannotated_reference",
            f"{len(placeholder)} symbol(s) still have placeholder references "
            f"(e.g. {placeholder[:3]}). kicad_draft numbers them with renumber "
            f"and \"by\": \"missing\".",
        )

    # Missing value / footprint — flag as warnings since some symbols
    # legitimately have no footprint (test points, mounting holes).
    for sym in sch.symbols:
        if not (sym.value or "").strip():
            report.add(
                "warning",
                "missing_value",
                f"Symbol '{sym.reference}' has no Value field",
                location=f"{sym.reference} @ {sym.position.x:.2f},{sym.position.y:.2f}",
            )
        if not (sym.footprint or "").strip() and not sym.reference.startswith("#"):  # a power symbol has none
            report.add(
                "warning",
                "missing_footprint",
                f"Symbol '{sym.reference}' has no Footprint field",
                location=f"{sym.reference} @ {sym.position.x:.2f},{sym.position.y:.2f}",
            )

    return report


# ---------------------------------------------------------------------------
# Tier 2: kicad-cli wrappers
# ---------------------------------------------------------------------------


def _find_kicad_cli() -> Optional[str]:
    """Return the path to ``kicad-cli`` or ``None`` if KiCad is not installed.

    Looks in KiCad's install locations as well as on ``PATH``; see
    :func:`kiassist_utils.kicad.cli.find_kicad_cli`.
    """
    cli = find_kicad_cli()
    return str(cli.path) if cli else None


def _run_kicad_cli(
    args: List[str], *, timeout: float = 120.0
) -> tuple[int, str, str]:
    """Run ``kicad-cli`` with *args*; return ``(returncode, stdout, stderr)``.

    Raises :class:`FileNotFoundError` if KiCad is not installed.
    """
    cli = _find_kicad_cli()
    if cli is None:
        raise FileNotFoundError("kicad-cli not found; is KiCad installed?")
    return run_kicad_cli(cli, args, timeout=timeout)


def _report_findings(data: Dict[str, Any]) -> List[tuple[Dict[str, Any], Optional[str]]]:
    """Collect ``(finding, sheet path)`` pairs from an ERC or DRC report.

    ERC reports keep their violations per sheet.  DRC reports keep three
    top-level lists, all of which matter: rule violations, connections still
    to be routed, and differences from the schematic.
    """
    found: List[tuple[Dict[str, Any], Optional[str]]] = []
    for sheet in data.get("sheets") or []:
        for violation in sheet.get("violations") or []:
            found.append((violation, sheet.get("path")))
    for key in ("violations", "unconnected_items", "schematic_parity"):
        for violation in data.get(key) or []:
            found.append((violation, None))
    return found


def _parse_kicad_report_json(text: str) -> Optional[List[Dict[str, Any]]]:
    """Parse a ``kicad-cli ... --format json`` report into a flat issue list.

    Returns ``None`` when *text* is not a report, so that a failed run is
    never mistaken for a clean one.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    issues: List[Dict[str, Any]] = []
    for v, sheet_path in _report_findings(data):
        sev_raw = v.get("severity") or "warning"
        sev = sev_raw.lower()
        if sev not in ("error", "warning", "info"):
            logger.debug(
                "Unrecognised severity %r in kicad-cli report; defaulting to 'warning'",
                sev_raw,
            )
            sev = "warning"
        loc_bits: List[str] = []
        if sheet_path and sheet_path != "/":
            loc_bits.append(f"sheet {sheet_path}")
        for item in v.get("items") or []:
            bit = item.get("description") or ""
            pos = item.get("pos") or {}
            if pos:
                bit = f"{bit} ({pos.get('x', '?')}, {pos.get('y', '?')})".strip()
            # A part has a name.  Tracks, vias, wires and labels are only found by their id.
            if "uuid" in item and not _PART.search(bit):
                bit = f"{bit} [{item['uuid']}]".strip()
            if bit:
                loc_bits.append(bit)
        issues.append(
            {
                "severity": sev,
                "code": v.get("type", "violation"),
                "message": v.get("description", ""),
                "location": "; ".join(loc_bits) if loc_bits else None,
            }
        )
    return issues


def _make_report(command: List[str], target: Path, timeout: float = 120.0) -> tuple[str, str]:
    """Run an ERC/DRC *command* on *target*.

    Returns the report, empty if there is none, and how the run ended.
    """
    with tempfile.TemporaryDirectory(prefix="kiassist-check-") as tmp:
        out_path = Path(tmp) / "report.json"
        rc, stdout, stderr = _run_kicad_cli(
            [*command, "--format", "json", "--output", str(out_path), str(target)], timeout=timeout
        )
        try:
            text = out_path.read_text(encoding="utf-8")
        except OSError:
            text = ""
    return text, f"(exit code {rc}): {stderr.strip() or stdout.strip() or 'no output'}"


def _run_check(report: ValidationReport, command: List[str], target: Path) -> ValidationReport:
    """Run an ERC/DRC *command* on *target* and add its findings to *report*."""
    text, ending = _make_report(command, target)
    issues = _parse_kicad_report_json(text)
    if issues is None:
        report.add("error", "kicad_cli_failed", f"KiCad did not produce a report {ending}")
        return report
    for issue in issues:
        report.add(**issue)
    return report


@dataclass(frozen=True)
class Violation:
    """One finding of ERC or DRC, with all that KiCad's report says about it."""

    group: str  # "violations", "unconnected_items" or "schematic_parity"
    code: str  # KiCad's name for the kind of finding, e.g. "clearance"
    severity: str  # "error" or "warning"
    message: str
    items: tuple[str, ...]
    ids: tuple[str, ...]
    sheet: str = ""

    def __str__(self) -> str:
        about = f": {', '.join(self.items)}" if self.items else ""
        return f"{self.message}{about}{f' (sheet {self.sheet})' if self.sheet not in ('', '/') else ''}"


@dataclass(frozen=True)
class CheckReport:
    """A whole ERC or DRC report."""

    violations: List[Violation]
    ignored: Dict[str, str]  # checks that are switched off, by code


def full_report(command: List[str], target: str | os.PathLike, *, timeout: float = 600.0) -> CheckReport:
    """Run an ERC/DRC *command*, such as ``["pcb", "drc", "--refill-zones"]``, and return all of its report.

    KiCad leaves out what the user excluded.  Raises :class:`OSError` when KiCad is not installed or made no report.
    """
    text, ending = _make_report(command, Path(target), timeout)
    try:
        data = json.loads(text)
        groups = [("violations", sheet["violations"], sheet.get("path") or "") for sheet in data.get("sheets") or []]
        groups += [(name, data.get(name) or [], "") for name in ("violations", "unconnected_items", "schematic_parity")]
        return CheckReport(
            [
                Violation(
                    group, found["type"], found.get("severity") or "warning", found.get("description") or "",
                    tuple(item.get("description") or "" for item in found.get("items") or []),
                    tuple(item.get("uuid") or "" for item in found.get("items") or []), sheet,
                )
                for group, violations, sheet in groups for found in violations
            ],
            {check["key"]: check.get("description") or check["key"] for check in data.get("ignored_checks") or []},
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise OSError(f"KiCad did not produce a report {ending}") from exc


def run_sch_erc(path: str | os.PathLike) -> ValidationReport:
    """Run KiCad's ERC on a schematic and return a structured report."""
    report = ValidationReport(tool="kicad-cli sch erc")
    p = Path(path)

    if _find_kicad_cli() is None:
        report.available = False
        report.summary = (
            "kicad-cli not installed; install KiCad to enable ERC. "
            "Use schematic_lint for pure-Python checks."
        )
        return report

    if not p.exists():
        report.add("error", "file_not_found", f"Schematic not found: {p}")
        return report

    _run_check(report, ["sch", "erc"], p)
    _name_supplies(report, p)
    return report


def _name_supplies(report: ValidationReport, schematic: Path) -> None:
    """Write the net beside a power symbol, which KiCad only calls ``#PWR03``."""
    from .kicad.circuit import sheets_of
    from .kicad.design import find_design
    from .kicad.session import KiCadError

    if not any("Symbol #" in (issue.location or "") for issue in report.issues):
        return
    try:
        nets = {
            symbol.reference: symbol.value for _, _, sheet in sheets_of(find_design(schematic)) for symbol in sheet.symbols
            if symbol.reference.startswith("#")
        }
    except (KiCadError, OSError, ValueError) as exc:
        logger.debug("The power symbols of %s could not be read: %s", schematic, exc)
        return
    for issue in report.issues:
        issue.location = issue.location and re.sub(
            r"Symbol (#\w+)", lambda found: f"{found[0]} ({nets[found[1]]})" if nets.get(found[1]) else found[0], issue.location,
        )


def run_pcb_drc(path: str | os.PathLike) -> ValidationReport:
    """Run KiCad's DRC on a board and return a structured report.

    With a schematic of the same name next to it, the board is also compared
    with that: parts, footprints and nets have to agree.
    """
    report = ValidationReport(tool="kicad-cli pcb drc")
    p = Path(path)

    if _find_kicad_cli() is None:
        report.available = False
        report.summary = "kicad-cli not installed; install KiCad to enable DRC."
        return report

    if not p.exists():
        report.add("error", "file_not_found", f"PCB not found: {p}")
        return report

    compared = p.with_suffix(".kicad_sch").is_file()
    _run_check(report, ["pcb", "drc", *(["--schematic-parity"] if compared else [])], p)
    if not compared:
        report.summary = f"{report._auto_summary()}. No {p.stem}.kicad_sch next to it, so not compared with a schematic"
    return report
