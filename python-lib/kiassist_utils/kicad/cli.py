"""Locate and run ``kicad-cli``.

KiCad's installers do not put ``kicad-cli`` on ``PATH`` on macOS or Windows,
and an app started from the Dock or Start menu gets a minimal ``PATH`` even
when the user's shell profile adds it.  So the standard install locations are
searched as well.
"""

from __future__ import annotations

import logging
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..config_store import kiassist_home

logger = logging.getLogger(__name__)

Version = Tuple[int, ...]

#: First KiCad release with the schematic API and ``kicad-cli api-server``.
MIN_API_VERSION: Version = (11,)

_CLI_NAME = "kicad-cli.exe" if os.name == "nt" else "kicad-cli"


@dataclass(frozen=True)
class KiCadCli:
    """A ``kicad-cli`` executable found on this machine."""

    path: Path
    version: Version = ()

    @property
    def supports_api(self) -> bool:
        """True when this KiCad can run the schematic API and windowless server."""
        return self.version[:1] >= MIN_API_VERSION

    @property
    def version_text(self) -> str:
        return ".".join(str(part) for part in self.version) or "unknown"


def parse_version(text: str) -> Version:
    """Turn ``"11.0.0-rc1"`` into ``(11, 0, 0)``; ``()`` when there is none."""
    match = re.search(r"\d+(?:\.\d+)*", text or "")
    return tuple(int(part) for part in match.group(0).split(".")) if match else ()


def _install_locations() -> List[Path]:
    """Standard places KiCad's own installers put ``kicad-cli``."""
    if sys.platform == "darwin":
        found: List[Path] = []
        for apps in (Path("/Applications"), Path.home() / "Applications"):
            # The official image installs a "KiCad" folder; nightlies and
            # side-by-side installs use names such as "KiCad 11".
            for pattern in ("KiCad*/KiCad*.app", "KiCad*.app"):
                for bundle in sorted(apps.glob(pattern)):
                    found.append(bundle / "Contents" / "MacOS" / _CLI_NAME)
        return found
    if os.name == "nt":
        roots = [
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramW6432"),
            os.environ.get("LOCALAPPDATA") and os.path.join(os.environ["LOCALAPPDATA"], "Programs"),
        ]
        return [
            exe
            for root in dict.fromkeys(r for r in roots if r)
            for exe in sorted(Path(root, "KiCad").glob(f"*/bin/{_CLI_NAME}"))
        ]
    return [Path(p, _CLI_NAME) for p in ("/usr/bin", "/usr/local/bin", "/snap/bin")]


_version_cache: Dict[Tuple[str, int], Version] = {}


def _version_key(path: Path) -> Tuple[str, int]:
    try:
        return str(path), path.stat().st_mtime_ns
    except OSError:
        return str(path), 0


def _read_version(path: Path) -> Version:
    """Return the version of the KiCad that *path* belongs to.

    The version is read from the install itself where possible, which is
    quicker than running ``kicad-cli version``.
    """
    key = _version_key(path)
    if key in _version_cache:
        return _version_cache[key]

    version: Version = ()
    if sys.platform == "darwin":
        plist = path.resolve().parent.parent / "Info.plist"
        try:
            info = plistlib.loads(plist.read_bytes())
            version = parse_version(str(info.get("CFBundleShortVersionString", "")))
        except Exception:  # noqa: BLE001 - fall through to asking the CLI
            version = ()
    elif os.name == "nt":
        version = parse_version(path.parent.parent.name)
    if not version:
        try:
            proc = subprocess.run(  # noqa: S603 - path found by us or set by the user
                [str(path), "version"], capture_output=True, text=True, timeout=30, check=False,
                env={**os.environ, **settings_environment(())},
            )
            version = parse_version(proc.stdout)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Could not read the version of %s: %s", path, exc)
    _version_cache[key] = version
    return version


def settings_environment(version: Version) -> Dict[str, str]:
    """Return variables that keep ``kicad-cli`` from making up settings.

    ``kicad-cli`` writes default settings when it finds none.  KiCad then takes
    itself for set up, and on its first start no longer offers to take over the
    settings of an older version.  So until the user has opened KiCad, it gets
    a settings folder of KiAssist's own.

    The user's library tables are written later still, when the symbol or
    footprint editor is first opened.  KiCad knows no part until then, so the
    folder of KiAssist's own also lists the libraries KiCad comes with.
    """
    from ..kicad_parser.library import _kicad_config_dir

    own = kiassist_home() / "kicad-settings"
    if version:
        name = ".".join(map(str, version[:2]))
        user = _kicad_config_dir().parent / name
        added = _add_library_tables(user, own / name)
        if not added and (user / "kicad_common.json").is_file():
            return {}
    own.mkdir(parents=True, exist_ok=True)
    return {"KICAD_CONFIG_HOME": str(own)}


def _add_library_tables(user: Path, own: Path) -> bool:
    """List in *own* the libraries of the user and, for a missing table, KiCad's.

    Returns False when there is nothing to add to what the user has.
    """
    from ..kicad_parser.library import stock_library_table

    names = {"sym-lib-table": "sym_lib_table", "fp-lib-table": "fp_lib_table"}
    missing = [name for name in names if not (user / name).is_file() and stock_library_table(name)]
    if not missing:
        return False
    own.mkdir(parents=True, exist_ok=True)
    texts = {}
    for name, tag in names.items():
        table = stock_library_table(name) if name in missing else user / name
        texts[name] = (
            f'({tag}\n  (version 7)\n  (lib (name "KiCad") (type "Table") (uri "{table.as_posix()}") '
            '(options "") (descr ""))\n)\n'
        )
    common = user / "kicad_common.json"  # has the user's path variables
    copy = own / common.name
    if common.is_file() and not (copy.is_file() and copy.stat().st_mtime >= common.stat().st_mtime):
        copy.write_bytes(common.read_bytes())
    for name, text in texts.items():
        file = own / name
        if not file.is_file() or file.read_text(encoding="utf-8") != text:
            file.write_text(text, encoding="utf-8")
    return True


def find_kicad_clis() -> List[KiCadCli]:
    """Return every ``kicad-cli`` found, newest version first."""
    candidates: List[Path] = []
    on_path = shutil.which("kicad-cli")
    if on_path:
        candidates.append(Path(on_path))
    candidates.extend(_install_locations())

    found: List[KiCadCli] = []
    seen = set()
    for candidate in candidates:
        try:
            real = candidate.resolve()
            if real in seen or not real.is_file():
                continue
        except OSError:
            continue
        seen.add(real)
        found.append(KiCadCli(candidate, _read_version(candidate)))
    found.sort(key=lambda cli: cli.version, reverse=True)
    return found


def find_kicad_cli(min_version: Version = ()) -> Optional[KiCadCli]:
    """Return the ``kicad-cli`` to use, or ``None``.

    The ``KICAD_CLI`` environment variable wins when it names an existing
    file.  Otherwise the newest installed version is used.  Installs older
    than *min_version* are skipped.
    """
    override = os.environ.get("KICAD_CLI")
    if override and Path(override).is_file():
        cli = KiCadCli(Path(override), _read_version(Path(override)))
        if cli.version >= min_version:
            return cli
    for cli in find_kicad_clis():
        if cli.version >= min_version:
            return cli
    return None


def run_kicad_cli(
    executable: str | os.PathLike,
    args: Sequence[str],
    *,
    timeout: float = 120.0,
) -> Tuple[int, str, str]:
    """Run ``kicad-cli`` and return ``(returncode, stdout, stderr)``.

    The process is ended when the surrounding tool call is stopped (see
    :mod:`kiassist_utils.cancellation`), which raises :class:`Cancelled`.
    A timeout is reported as return code 124.
    """
    proc = subprocess.Popen(  # noqa: S603 - controlled argv, no shell
        [str(executable), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **settings_environment(_version_cache.get(_version_key(Path(executable)), ()))},
    )
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.2)
            return proc.returncode, stdout, stderr
        except subprocess.TimeoutExpired:
            cancelled = is_cancelled()
            if not cancelled and time.monotonic() < deadline:
                continue
            proc.kill()
            proc.communicate()
            if cancelled:
                raise Cancelled("Stopped by the user.") from None
            return 124, "", f"kicad-cli timed out after {timeout:g}s"
