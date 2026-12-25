"""The calls about looking at a part before it is saved: by its number, from a file, from a library, or by its values.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.  The
parts stay here, and the windows only have their descriptions.  So the main
window and the dock show, change and save a part in the same way.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import tempfile
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from .cancellation import Cancelled, is_cancelled
from .config_keys import ConfigKeys
from .config_store import load_config, update_config
from .design_api import DesignCalls
from .importer import part_lookup
from .importer.drawn_symbol import drawn_parts
from .importer.library_index import current_index
from .importer.library_writer import write_symbol_to_library
from .importer.loaded_part import (
    Drawing, LoadedPart, fields_of, library_footprint, library_symbol, read_rules, write_rules,
)
from .importer.models import FieldSet, ImportedComponent
from .importer.part_files import read_files
from .importer.part_library import Target, look_up, named_target, project_target, save_part
from .importer.pin_pads import footprint_pad_numbers, symbol_pin_numbers
from .importer.same_footprint import find_same
from .importer.same_part import Comparison, compare, completed, existing_part
from .importer.simple_parts import SYMBOLS, SimplePart, from_catalogue, from_words
from .kicad.circuit import reference_key
from .kicad.cli import find_kicad_cli, run_kicad_cli
from .kicad.part_search import own_parts, words_of
from .kicad.session import KiCadError
from .kicad_parser.footprint import footprint_node
from .kicad_parser.library import LibraryDiscovery, is_from_kicad, kicad_documents_dir
from .kicad_parser.sexpr import QStr, parse, serialize

logger = logging.getLogger(__name__)

NO_PROJECT = "Open a project first. The part goes into its library."
#: Parts that were looked at last.  A whole library may be opened at once.
_KEPT = 240
#: KiCad's own symbols that a search shows.
_FROM_KICAD = 6
#: What EasyEDA calls the parts that KiCad has a symbol and footprint for.
_SIMPLE_PREFIXES = {"R", "C", "L", "D"}
#: Something larger is no part.
_LARGEST_FILE = 200_000_000


class PartExists(KiCadError):
    """The library has a part of this name, and the user did not say what to do with it."""

    def __init__(self, comparison: Comparison) -> None:
        super().__init__(f"There is a part {comparison.there} already.")
        self.comparison = comparison


# ------------------------------------------------------------------ pictures


def _svg(content: bytes) -> str:
    return "data:image/svg+xml;base64," + base64.b64encode(content).decode("ascii")


def _without_texts(footprint: str) -> str:
    """Return a footprint without its texts, which are mostly longer than the part and make it small on a picture."""
    tree = [node for node in parse(footprint) if not (isinstance(node, list) and node[:1] == ["fp_text"])]
    for node in tree:
        if isinstance(node, list) and node[:1] == ["property"] and len(node) > 2:
            node[2] = QStr("")
    return serialize(tree)


def _drawn(command: str, options: Sequence[str], source: Path, folder: Path) -> List[str]:
    """Have KiCad draw a library, and return its pictures."""
    cli = find_kicad_cli()
    if cli is None:
        raise KiCadError("KiCad was not found.")
    pictures = folder / "pictures"
    pictures.mkdir()
    run_kicad_cli(cli.path, [command, "export", "svg", *options, "--output", str(pictures), str(source)], timeout=30)
    files = sorted(pictures.glob("*.svg"), key=lambda file: reference_key(file.stem))
    if not files:
        raise KiCadError("KiCad drew nothing.")
    return [_svg(file.read_bytes()) for file in files]


@lru_cache(maxsize=64)
def _symbol_pictures(symbol: str, prefix: str, value: str) -> Tuple[str, ...]:
    with tempfile.TemporaryDirectory(prefix="kiassist-svg-", ignore_cleanup_errors=True) as folder:
        library = Path(folder) / "part.kicad_sym"
        part = ImportedComponent("part", FieldSet(reference=prefix, value=value), symbol_sexpr=symbol)
        write_symbol_to_library(part, library)
        return tuple(_drawn("sym", (), library, Path(folder)))


@lru_cache(maxsize=64)
def footprint_picture(footprint: str) -> str:
    """Return KiCad's drawing of the text of a footprint file."""
    with tempfile.TemporaryDirectory(prefix="kiassist-svg-", ignore_cleanup_errors=True) as folder:
        library = Path(folder) / "part.pretty"
        library.mkdir()
        (library / "part.kicad_mod").write_text(_without_texts(footprint), encoding="utf-8")
        return _drawn("fp", ("--layers", "F.Cu,B.Cu,F.SilkS,F.CrtYd,Edge.Cuts"), library, Path(folder))[0]


def _pictures(part: LoadedPart) -> Tuple[List[str], str]:
    """Return pictures of each unit of the symbol, and of the footprint, as KiCad draws them."""
    def tried(draw: Callable[[], Any], without: Any) -> Any:
        try:
            return draw()
        except (OSError, ValueError, KiCadError) as exc:
            logger.warning("No picture of %s: %s", part.name, exc)
            return without

    prefix, value = part.fields.reference or "U", part.fields.value or part.name
    with ThreadPoolExecutor(2) as pool:
        symbol = pool.submit(tried, lambda: list(_symbol_pictures(part.symbol.text, prefix, value)), []) if part.symbol else None
        footprint = tried(lambda: footprint_picture(part.footprint.text), "") if part.footprint else ""
        return symbol.result() if symbol else [], footprint


# -------------------------------------------------------------------- words


#: Where the part number is in the address of a page: the maker's, or LCSC's.
_LINKS = (
    (re.compile(r"(?:lcsc|jlcpcb|easyeda)\.com$"), re.compile(r"[/_-](C\d{3,})(?![\dA-Za-z])", re.IGNORECASE), "lcsc"),
    (re.compile(r"digikey\.[a-z.]+$"), re.compile(r"/detail/[^/]+/([^/]+)"), "mpn"),
    (re.compile(r"mouser\.[a-z.]+$"), re.compile(r"/ProductDetail/(?:[^/]+/)?([^/]+)", re.IGNORECASE), "mpn"),
    (re.compile(r"snap(?:eda|magic)\.com$"), re.compile(r"/parts/([^/]+)"), "mpn"),
    (re.compile(r"octopart\.com$"), re.compile(r"/part/[^/]+/([^/]+)"), "mpn"),
    (re.compile(r"ultralibrarian\.com$"), re.compile(r"/details/[^/]+/[^/]+/([^/]+)"), "mpn"),
    (re.compile(r"componentsearchengine\.com$"), re.compile(r"/part-view/([^/]+)"), "mpn"),
)


def number_in(words: str) -> Dict[str, str]:
    """Return the part number in a link to a shop or CAD site, or LCSC's own number, as ``mpn`` or ``lcsc``."""
    words = words.strip()
    if re.fullmatch(r"C\d{3,}", words, re.IGNORECASE):
        return {"mpn": "", "lcsc": words.upper()}
    link = urlparse(words) if re.match(r"https?://\S+$", words) else None
    for site, path, kind in _LINKS if link and link.hostname else ():
        if site.search(link.hostname) and (match := path.search(link.path)):
            return {"mpn": "", "lcsc": "", kind: unquote(match[1]).upper() if kind == "lcsc" else unquote(match[1])}
    return {"mpn": "", "lcsc": ""}


# -------------------------------------------------------------------- calls


class LoadingCalls(DesignCalls):
    """The calls about a part that is not saved yet, and about where new parts go."""

    _project_dir: Optional[str]
    _libraries_changed: Callable[[], None]

    def _start_part_calls(self) -> None:
        self._loaded: "OrderedDict[str, LoadedPart]" = OrderedDict()
        self._loaded_lock = threading.Lock()

    def _loaded_part(self, part_id: str) -> LoadedPart:
        with self._loaded_lock:
            found = self._loaded.get(part_id)
            if found is None:
                raise KiCadError("This part was looked at some time ago. Open it again.")
            self._loaded.move_to_end(part_id)
            return found

    def _keep(self, *parts: LoadedPart) -> None:
        with self._loaded_lock:
            for part in parts:
                self._loaded[part.id] = part
            while len(self._loaded) > _KEPT:
                self._loaded.popitem(last=False)

    def _discovery(self) -> LibraryDiscovery:
        return LibraryDiscovery(project_dir=self._project_dir)

    # -------------------------------------------------------------- finding

    def find_own_parts(self, words: str) -> Dict[str, Any]:
        """Look on this computer for *words*, a part number or a link: in the design, the libraries, and KiCad's.

        ``number`` is the part that a link leads to, and ``simple`` are the
        resistors, capacitors or inductors that the words describe.
        """
        number = number_in(words)
        words = number["mpn"] or number["lcsc"] or words.strip()
        in_design, in_libraries, notes = own_parts(words_of(words), self._design_path())
        from_kicad: List[Dict[str, Any]] = []
        try:
            index = current_index(self._project_dir)
            kicads = {library["nickname"] for library in index.list_symbol_libraries() if is_from_kicad(library["uri"])}
            from_kicad = [
                {"lib_id": f"{one['library']}:{one['name']}", "description": one["description"], "footprint": one["footprint"]}
                for one in index.search_symbols(words, max_results=200) if one["library"] in kicads
            ][:_FROM_KICAD]
        except OSError as exc:
            notes.append(f"KiCad’s libraries were not looked through: {exc}")
        chosen = self._simple_symbols()
        return {
            "success": True, "words": words, "number": number, "in_design": in_design, "in_libraries": in_libraries,
            "in_kicad": from_kicad, "notes": notes, "simple": [
                {
                    "kind": part.kind, "value": part.value, "package": part.package, "specs": part.specs, "text": part.text,
                    "symbol": part.symbol(chosen), "footprint": part.footprint,
                }
                for part in from_words(words)
            ],
        }

    def find_cad_files(self, mpn: str, manufacturer: str = "") -> Dict[str, Any]:
        """Say which sites have a symbol and footprint of a part to download.  Only its number is sent there."""
        if not mpn.strip():
            return {"success": True, "sites": []}
        with ThreadPoolExecutor(2) as pool:
            library = pool.submit(part_lookup._ultralibrarian_search, mpn)
            others, _ = part_lookup._octopart_cad_models(manufacturer, mpn) if manufacturer else ([], "")
            found = [library.result(), *others]
        return {"success": True, "sites": [
            {
                "site": site.partner, "url": site.download_url, "has_symbol": site.has_symbol,
                "has_footprint": site.has_footprint, "has_model": site.has_3d_model,
            }
            for site in found if site and re.match(r"https?://", site.download_url)
        ]}

    def find_drawings(self, kind: str, words: str, library: str = "") -> Dict[str, Any]:
        """Look for a symbol or a footprint in KiCad's libraries, to use it for a part.

        Args:
            kind: ``"symbol"`` or ``"footprint"``.
        """
        index = current_index(self._project_dir)
        if words.strip():
            search = index.search_symbols if kind == "symbol" else index.search_footprints
            found = search(words, library_name=library or None, max_results=40)
        else:
            found = index.list_library(library, kind, max_results=200) if library else []
        return {"success": True, "found": [
            {"link": f"{one['library']}:{one['name']}", "description": one.get("description", "")} for one in found
        ]}

    # -------------------------------------------------------------- loading

    def load_part(self, mpn: str = "", lcsc: str = "") -> Dict[str, Any]:
        """Fetch symbol, footprint and 3D model of a part and show them.  Nothing is saved yet.

        Only the part number is sent, to Octopart, JLCPCB and EasyEDA.
        """
        def work(_path: str) -> Dict[str, Any]:
            def progress(stage: str) -> None:
                if is_cancelled():
                    raise Cancelled("Stopped by the user.")
                self._say(stage)

            folder: "tempfile.TemporaryDirectory[str]" = tempfile.TemporaryDirectory(
                prefix="kiassist-loaded-", ignore_cleanup_errors=True,
            )
            progress("Getting the part")
            result = part_lookup.import_by_part(mpn=mpn, lcsc=lcsc, output_dir=folder.name, on_progress=progress, partners=False)
            if not result.success or result.component is None:
                raise KiCadError(result.error or "This part was not found.")
            loaded = LoadedPart.of(result.component, self._rules(), "EasyEDA", folders=[folder], warnings=result.warnings)
            if (loaded.fields.reference or "").rstrip("?") in _SIMPLE_PREFIXES and loaded.fields.lcsc_pn:
                progress("Reading its values")
                rows = part_lookup.jlcpcb_parts(loaded.fields.lcsc_pn, 1, specs=True)
                simple = from_catalogue(rows[0]) if rows and rows[0].get("lcsc_pn") == loaded.fields.lcsc_pn else None
                if simple:
                    self._draw_simple(loaded, simple)
            progress("Drawing it")
            self._keep(loaded)
            return {"part": self._describe(loaded)}

        return self._job(work, needs_design=False)

    def _draw_simple(self, loaded: LoadedPart, simple: SimplePart) -> None:
        """Draw a part with KiCad's symbol and footprint for its kind and size.  Its own drawings stay to be chosen."""
        discovery = self._discovery()
        try:
            symbol, _ = library_symbol(simple.symbol(self._simple_symbols()), discovery)
            footprint = library_footprint(simple.footprint, discovery, self._project_dir)
        except KiCadError as exc:
            logger.info("%s keeps its own drawings: %s", loaded.name, exc)
            return
        loaded.simple, loaded.name = simple, simple.name
        loaded.symbol, loaded.footprint = symbol, footprint
        loaded.own_symbol, loaded.own_footprint = (own or drawing for own, drawing in (
            (loaded.own_symbol, symbol), (loaded.own_footprint, footprint),
        ))
        loaded.fields.value, loaded.fields.reference = simple.value, simple.prefix
        loaded.fields.package = loaded.fields.package or simple.package
        loaded.fields.extra.update(simple.specs)

    def load_simple_part(self, kind: str, value: str, package: str, specs: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Show a resistor, capacitor or inductor that :meth:`find_own_parts` made from the words, without a number."""
        def load() -> LoadedPart:
            if kind not in SYMBOLS:
                raise KiCadError(f"There is no simple part “{kind}”.")
            simple = SimplePart(kind, value, package, dict(specs or {}))
            loaded = LoadedPart.of(ImportedComponent(simple.name, FieldSet()), self._rules(), "KiCad’s libraries")
            self._draw_simple(loaded, simple)
            if not loaded.symbol:
                raise KiCadError(f"KiCad has no {simple.symbol(self._simple_symbols())} or {simple.footprint or 'footprint for it'} here.")
            loaded.fields.package = ""  # its footprint says it
            loaded.keep = True
            return loaded

        return self._new_part(load)

    def load_library_part(self, lib_id: str) -> Dict[str, Any]:
        """Show a part of a library that KiCad knows."""
        def load() -> LoadedPart:
            discovery = self._discovery()
            symbol, definition = library_symbol(lib_id, discovery)
            fields, names = fields_of(definition)
            footprint, warnings = Drawing(""), []
            if fields.footprint:
                try:
                    footprint = library_footprint(fields.footprint, discovery, self._project_dir)
                except KiCadError as exc:
                    warnings.append(str(exc))
            return LoadedPart(
                definition.name, fields, symbol, footprint, warnings=warnings, source=lib_id, names=names, keep=True,
            )

        return self._new_part(load)

    def open_drawn_part(self, name: str) -> Dict[str, Any]:
        """Show a part whose symbol the assistant drew, see :mod:`.importer.drawn_symbol`."""
        def load() -> LoadedPart:
            drawn = drawn_parts.get(name)
            if drawn is None:
                raise KiCadError(f"The symbol of {name} is not there any more. Ask the assistant to draw it again.")
            drawn.follow(self._rules())
            return drawn

        return self._new_part(load)

    def _new_part(self, load: Callable[[], LoadedPart]) -> Dict[str, Any]:
        try:
            loaded = load()
            self._keep(loaded)
            return {"success": True, "part": self._describe(loaded)}
        except (KiCadError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}

    def get_loaded_part(self, part_id: str) -> Dict[str, Any]:
        """Show a part that was loaded before, such as one of several from a file."""
        return self._new_part(lambda: self._loaded_part(part_id))

    def load_files(self, files: Sequence[Mapping[str, str]], into: str = "") -> Dict[str, Any]:
        """Read ZIP archives, symbols, footprints and 3D models that the user chose or dropped.

        Each file is a part of its own, unless it is one that *into* lacks:
        then *into* gets it.  ``problems`` says what could not be read.

        Args:
            files: Each with its ``name`` and its ``content`` as base64.
            into:  The part that is shown.
        """
        def work(_path: str) -> Dict[str, Any]:
            self._say("Reading the files")
            folder: "tempfile.TemporaryDirectory[str]" = tempfile.TemporaryDirectory(
                prefix="kiassist-loaded-", ignore_cleanup_errors=True,
            )
            given = []
            for number, file in enumerate(files):
                place = Path(folder.name) / f"file{number}" / (Path(str(file["name"]).replace("\\", "/")).name or "file")
                if len(file["content"]) > _LARGEST_FILE:
                    raise KiCadError(f"{place.name} is too large for a part.")
                place.parent.mkdir()
                try:
                    place.write_bytes(base64.b64decode(file["content"], validate=True))
                except binascii.Error as exc:
                    raise KiCadError(f"{place.name} did not arrive as a whole.") from exc
                given.append(place)
            found, problems = read_files(given, Path(folder.name) / "parts")
            rules, discovery = self._rules(), self._discovery()
            parts = []
            for one in found:
                loaded = LoadedPart.of(
                    one.part, rules, one.part.source_info, folders=[folder], warnings=one.warnings, footprints=one.footprints,
                )
                if not loaded.footprint and ":" in one.part.fields.footprint:
                    self._find_footprint(loaded, one.part.fields.footprint, discovery)
                parts.append(loaded)
            shown = self._loaded_part(into) if into else None
            if shown and len(parts) == 1 and self._belongs_to(parts[0], shown):
                shown.take_from(parts[0], [what for what in shown.missing() if what not in parts[0].missing()])
                return {"parts": [], "part": self._describe(shown), "problems": problems}
            self._keep(*parts)
            if not parts and not problems:
                problems = ["There is no part in these files."]
            return {"parts": [self._in_brief(part) for part in parts], "problems": problems, **(
                {"part": self._describe(parts[0])} if len(parts) == 1 else {}
            )}

        return self._job(work, needs_design=False)

    def _find_footprint(self, loaded: LoadedPart, link: str, discovery: LibraryDiscovery) -> None:
        try:
            loaded.footprint = loaded.own_footprint = library_footprint(link, discovery, self._project_dir)
        except KiCadError as exc:
            loaded.warnings.append(str(exc))

    @staticmethod
    def _belongs_to(part: LoadedPart, shown: LoadedPart) -> bool:
        """Say if a file has only what the part that is shown lacks, and is of the same part."""
        brings = [what for what in shown.missing() if what not in part.missing()]
        same = part_lookup.same_part_number
        numbers = [number for number in (shown.fields.mpn, shown.name) if number]
        named = any(same(number, other) for number in numbers for other in (part.fields.mpn, part.name) if other)
        return bool(brings) and named

    @staticmethod
    def _in_brief(part: LoadedPart) -> Dict[str, Any]:
        return {
            "id": part.id, "name": part.name, "source": part.source, "missing": part.missing(),
            "description": part.fields.description, "manufacturer": part.fields.manufacturer,
        }

    # ------------------------------------------------------------- describing

    def _describe(self, loaded: LoadedPart) -> Dict[str, Any]:
        """Return what the windows show of a part."""
        fields = loaded.fields
        symbols, footprint = _pictures(loaded)
        check = loaded.check()
        same = ""
        if loaded.footprint and not loaded.footprint.link:
            try:
                same = find_same(loaded.footprint.text, _footprint_name(loaded), fields.package, current_index(self._project_dir))
            except (OSError, ValueError) as exc:
                logger.warning("KiCad's footprints were not compared: %s", exc)
        shown: Dict[str, Any] = {
            "id": loaded.id, "name": loaded.name, "prefix": (fields.reference or "U").rstrip("?"), "mpn": fields.mpn,
            "manufacturer": fields.manufacturer, "package": fields.package, "description": fields.description,
            "datasheet": "" if fields.datasheet == "~" else fields.datasheet, "lcsc": fields.lcsc_pn, "value": fields.value,
            "source": loaded.source, "fields": loaded.rows(), "simple": loaded.simple.kind if loaded.simple else "",
            "has_symbol": bool(loaded.symbol), "has_footprint": bool(loaded.footprint),
            "has_model": any(path.is_file() for path in loaded.footprint.models),
            "symbol_pictures": symbols, "footprint_picture": footprint,
            "symbol_from": loaded.symbol.link or loaded.symbol.source,
            "footprint_from": loaded.footprint.link or loaded.footprint.source,
            # What can be gone back to, and what else there is to choose.
            "own_symbol": loaded.own_symbol.link or loaded.own_symbol.source if loaded.own_symbol.text != loaded.symbol.text else "",
            "own_footprint": loaded.own_footprint.link or loaded.own_footprint.source if loaded.own_footprint.text != loaded.footprint.text else "",
            "footprints": list(loaded.footprints) if len(loaded.footprints) > 1 else [],
            "kicad_footprint": same or "",
            "footprint_linked": bool(loaded.footprint.link), "copy_footprint": loaded.copy_footprint,
            "pins": len(symbol_pin_numbers(loaded.symbol.text)) if loaded.symbol else 0,
            "pads": len(footprint_pad_numbers(loaded.footprint.text)) if loaded.footprint else 0,
            "mismatch": check.error() if check else "",
            "warnings": [*loaded.warnings, *([check.warning()] if check and check.warning() else [])],
            "can_keep": loaded.can_keep, "keep": loaded.keep and loaded.can_keep,
        }
        return {**shown, **self._where_it_goes(loaded)}

    def _where_it_goes(self, loaded: LoadedPart, target: str = "") -> Dict[str, Any]:
        """Say into which library a part goes, and if one of its name is there."""
        try:
            where = self._target(target)
        except KiCadError:
            return {"library": "", "already_there": False}
        there = look_up(loaded.name, where)
        library = where.symbols if loaded.symbol else where.footprints
        return {
            "library": library.nickname if library else "",
            "already_there": there.symbol if loaded.symbol else there.footprint,
        }

    # -------------------------------------------------------------- changing

    def _changed(self, part_id: str, change: Callable[[LoadedPart], None]) -> Dict[str, Any]:
        def load() -> LoadedPart:
            loaded = self._loaded_part(part_id)
            change(loaded)
            return loaded

        return self._new_part(load)

    def change_part(
        self, part_id: str, name: Optional[str] = None, fields: Optional[Dict[str, Optional[str]]] = None,
        used: Optional[Dict[str, bool]] = None,
    ) -> Dict[str, Any]:
        """Take over a name, texts of fields, and which fields go onto the symbol, see :meth:`LoadedPart.change`."""
        return self._changed(part_id, lambda loaded: loaded.change(name, fields, used))

    def choose_symbol(self, part_id: str, link: str = "") -> Dict[str, Any]:
        """Draw a part with the symbol *link* of KiCad's libraries, or with its own one again."""
        def change(loaded: LoadedPart) -> None:
            loaded.symbol = library_symbol(link, self._discovery())[0] if link else loaded.own_symbol

        return self._changed(part_id, change)

    def choose_footprint(self, part_id: str, link: str = "") -> Dict[str, Any]:
        """Give a part the footprint *link* of KiCad's libraries, one of those that came with it, or its own one again."""
        def change(loaded: LoadedPart) -> None:
            if not link:
                loaded.footprint = loaded.own_footprint
            elif link in loaded.footprints:
                models = loaded.own_footprint.models
                loaded.footprint = Drawing(loaded.footprints[link], source=f"{link}, {loaded.source}", models=models)
            else:
                loaded.footprint = library_footprint(link, self._discovery(), self._project_dir)
            loaded.copy_footprint = False

        return self._changed(part_id, change)

    def copy_footprint(self, part_id: str, copy: bool = True) -> Dict[str, Any]:
        """Save a footprint of KiCad's libraries with the part, instead of using the one that is there."""
        def change(loaded: LoadedPart) -> None:
            loaded.copy_footprint = copy and bool(loaded.footprint.link)

        return self._changed(part_id, change)

    def take_from_part(self, part_id: str, other_id: str, what: Sequence[str]) -> Dict[str, Any]:
        """Give a part the drawings of another one: ``"symbol"``, ``"footprint"`` and ``"3D model"``."""
        return self._changed(part_id, lambda loaded: loaded.take_from(self._loaded_part(other_id), what))

    def get_part_model(self, part_id: str) -> Dict[str, Any]:
        """Return the 3D model of a part and the footprint that it stands on."""
        try:
            footprint, loaded = "", self._loaded_part(part_id)
            footprint = loaded.footprint.text
            file = next((path for path in loaded.footprint.models if path.suffix.lower() in (".step", ".stp")), None)
            # KiCad has a STEP file beside each of its VRML ones.
            file = file or next((
                path.with_suffix(".step") for path in loaded.footprint.models if path.with_suffix(".step").is_file()
            ), None)
            if file is None:
                raise KiCadError("There is no STEP file of this part to show.")
            step = base64.b64encode(file.read_bytes()).decode("ascii")
        except (KiCadError, OSError) as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True, "step": step, "footprint": footprint, **_model_place(footprint),
            "movable": not loaded.linked_footprint,
        }

    def place_part_model(self, part_id: str, offset: Sequence[float], rotate: Sequence[float]) -> Dict[str, Any]:
        """Move and turn the 3D model of a part on its footprint, in mm and degrees."""
        return self._changed(part_id, lambda loaded: loaded.place_model(offset, rotate))

    # -------------------------------------------------------------- targets

    def _target(self, target: str) -> Target:
        """Return the libraries for a part.

        Args:
            target: ``"project"``, ``"library"`` for the one in the settings,
                    a symbol library by its name in KiCad or its path, or
                    ``""`` for what the settings say.
        """
        settings = load_config()
        target = target or str(settings.get(ConfigKeys.NEW_PARTS_GO) or "project")
        if target == "project":
            if not self._project_dir:
                raise KiCadError(NO_PROJECT)
            return project_target(self._project_dir)
        usual = str(settings.get(ConfigKeys.LAST_SYM_LIB) or "")
        symbols = usual if target == "library" else target
        if not symbols:
            raise KiCadError("Choose the library for new parts first.")
        discovery = self._discovery()
        library = named_target(discovery, self._project_dir, symbols=symbols).symbols
        assert library is not None
        footprints = models = ""
        if usual and symbols == usual:
            footprints, models = (str(settings.get(key) or "") for key in (ConfigKeys.LAST_FP_LIB, ConfigKeys.LAST_MODELS_DIR))
        if not footprints:
            known = {entry.nickname for entry in discovery.list_footprint_libraries()}
            footprints = library.nickname if library.nickname in known else str(_folder_beside(library.path))
        return named_target(discovery, self._project_dir, symbols=symbols, footprints=footprints, models_dir=models)

    def _own_libraries(self) -> List[Dict[str, str]]:
        """Return the symbol libraries of the user that can be written, other than the project's one for new parts."""
        discovery = self._discovery()
        env = {"KIPRJMOD": str(self._project_dir)} if self._project_dir else {}
        usual = project_target(self._project_dir).symbols if self._project_dir else None
        found = []
        for entry in discovery.list_symbol_libraries():
            path = Path(entry.expanded(env))
            if is_from_kicad(entry.uri) or "${" in str(path) or not path.is_file() or usual and entry.nickname == usual.nickname:
                continue
            found.append({"id": entry.nickname, "path": str(path)})
        return sorted(found, key=lambda one: one["id"].lower())

    def get_part_targets(self) -> Dict[str, Any]:
        """Return the libraries that a part can go into.  ``usual`` is the one in the settings."""
        settings = load_config()
        usual = str(settings.get(ConfigKeys.NEW_PARTS_GO) or "project")
        library = str(settings.get(ConfigKeys.LAST_SYM_LIB) or "")
        project = project_target(self._project_dir).symbols if self._project_dir else None
        own = self._own_libraries()
        chosen = next((one["id"] for one in own if library in (one["id"], one["path"])), library)
        if chosen and chosen not in {one["id"] for one in own}:
            own.append({"id": chosen, "path": chosen})  # it is made with the first part
        return {
            "success": True, "usual": chosen if usual == "library" and chosen else "project",
            "project": project.nickname if project else "", "libraries": own,
        }

    def new_part_library(self, name: str) -> Dict[str, Any]:
        """Return where a new library of the user goes.  The first part that is saved into it makes it."""
        name = re.sub(r"[^\w .+-]", "", name).strip(" .")
        if not name:
            return {"success": False, "error": "The library needs a name."}
        if name in {entry.nickname for entry in self._discovery().list_symbol_libraries()}:
            return {"success": False, "error": f"KiCad has a library {name} already."}
        return {"success": True, "target": str(kicad_documents_dir() / "symbols" / f"{name}.kicad_sym")}

    def look_at_target(self, part_id: str, target: str = "") -> Dict[str, Any]:
        """Say into which library a part goes, and how it differs from the one that is there under its name."""
        try:
            loaded, where = self._loaded_part(part_id), self._target(target)
            there = existing_part(loaded, where)
        except (KiCadError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True, **self._where_it_goes(loaded, target),
            "comparison": compare(there, loaded).to_dict() if there else None,
        }

    # -------------------------------------------------------------- saving

    def save_loaded_part(
        self, part_id: str, target: str = "", existing: str = "", allow_pin_mismatch: bool = False,
    ) -> Dict[str, Any]:
        """Save a part into a library.

        Args:
            target:   Where to, see :meth:`_target`.
            existing: What to do when the library has a part of this name:
                      ``"use"`` it, ``"update"`` it with what it lacks,
                      ``"replace"`` it, or keep ``"both"``.  With ``""`` the
                      answer has the ``comparison`` of the two, and nothing is
                      saved.
        """
        def work(_path: str) -> Dict[str, Any]:
            try:
                return self._save(self._loaded_part(part_id), target, existing, allow_pin_mismatch)
            except PartExists as exc:
                return {"success": False, "error": str(exc), "comparison": exc.comparison.to_dict()}

        return self._job(work, needs_design=False)

    def _save(self, loaded: LoadedPart, target: str, existing: str, allow_pin_mismatch: bool) -> Dict[str, Any]:
        where = self._target(target)
        there = existing_part(loaded, where)
        if there is not None and existing not in ("use", "update", "replace", "both"):
            raise PartExists(compare(there, loaded))
        if there is not None and existing == "use":
            return {"lib_id": there.symbol.link or there.footprint.link, "warnings": []}
        part = completed(there, loaded) if there is not None and existing == "update" else loaded
        how = "replace" if there is not None and existing in ("update", "replace") else "add"
        component = part.component()
        if there is not None and existing == "both":
            component.name = self._free_name(loaded.name, where)
        self._say("Saving it")
        saved = save_part(component, where, symbol=how, footprint=how, model=how, allow_pin_mismatch=allow_pin_mismatch)
        self._libraries_changed()
        return {"lib_id": saved.symbol or saved.footprint, "warnings": saved.warnings}

    @staticmethod
    def _free_name(name: str, target: Target) -> str:
        """Return *name* with a number that neither a symbol nor a footprint has."""
        number = 2
        while (there := look_up(f"{name}_{number}", target)).symbol or there.footprint:
            number += 1
        return f"{name}_{number}"

    # -------------------------------------------------------------- settings

    @staticmethod
    def _rules() -> List[Any]:
        return read_rules(load_config().get(ConfigKeys.SYMBOL_FIELD_DEFAULTS))

    @staticmethod
    def _simple_symbols() -> Dict[str, str]:
        chosen = load_config().get(ConfigKeys.SIMPLE_PART_SYMBOLS)
        chosen = chosen if isinstance(chosen, dict) else {}
        return {kind: str(chosen.get(kind) or usual) for kind, usual in SYMBOLS.items()}

    def get_new_part_settings(self) -> Dict[str, Any]:
        """Return where new parts go, their fields, and the symbols of simple parts."""
        settings = load_config()
        targets = self.get_part_targets()
        return {
            "success": True, "goes": str(settings.get(ConfigKeys.NEW_PARTS_GO) or "project"),
            "project_library": targets["project"], "libraries": targets["libraries"],
            "symbols": str(settings.get(ConfigKeys.LAST_SYM_LIB) or ""),
            "footprints": str(settings.get(ConfigKeys.LAST_FP_LIB) or ""),
            "models": str(settings.get(ConfigKeys.LAST_MODELS_DIR) or ""),
            "footprint_libraries": sorted(
                (entry.nickname for entry in self._discovery().list_footprint_libraries() if not is_from_kicad(entry.uri)), key=str.lower,
            ),
            "fields": [rule.to_dict() for rule in self._rules()],
            "simple": self._simple_symbols(), "usual_simple": dict(SYMBOLS),
        }

    def set_new_part_settings(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        """Change some of :meth:`get_new_part_settings`, and return all of them."""
        try:
            new: Dict[str, Any] = {}
            if "goes" in changes:
                if changes["goes"] not in ("project", "library"):
                    raise ValueError("New parts go into the project or into a library.")
                new[ConfigKeys.NEW_PARTS_GO] = changes["goes"]
            for name, key in (
                ("symbols", ConfigKeys.LAST_SYM_LIB), ("footprints", ConfigKeys.LAST_FP_LIB), ("models", ConfigKeys.LAST_MODELS_DIR),
            ):
                if name in changes:
                    new[key] = str(changes[name] or "").strip()
            if "fields" in changes:
                new[ConfigKeys.SYMBOL_FIELD_DEFAULTS] = write_rules(changes["fields"])
            if "simple" in changes:
                chosen = {**self._simple_symbols(), **{kind: link for kind, link in changes["simple"].items() if kind in SYMBOLS}}
                discovery = self._discovery()
                for link in changes["simple"].values():
                    if link:
                        library_symbol(link, discovery)
                new[ConfigKeys.SIMPLE_PART_SYMBOLS] = chosen
            update_config(new)
        except (KiCadError, ValueError, OSError) as exc:
            return {"success": False, "error": str(exc)}
        return self.get_new_part_settings()


def _folder_beside(library: Path) -> Path:
    """Return where the footprints of a symbol library go: beside it, or as KiCad has them in its own folders."""
    folder = library.parent
    if folder.name.lower() == "symbols":
        folder = folder.parent / "footprints"
    return folder / f"{library.stem}.pretty"


def _footprint_name(loaded: LoadedPart) -> str:
    node = footprint_node(parse(loaded.footprint.text))
    return str(node[1]).rpartition(":")[2] if node else ""


def _model_place(footprint: str) -> Dict[str, List[float]]:
    """Return how a footprint moves and turns its first 3D model."""
    node = footprint_node(parse(footprint)) if footprint else None
    model = next((item for item in node or () if isinstance(item, list) and item[:1] == ["model"]), [])
    said = {item[0]: item[1] for item in model[2:] if isinstance(item, list) and len(item) > 1 and isinstance(item[1], list)}
    return {
        name: [float(number) for number in said[name][1:4]] if name in said else [usual] * 3
        for name, usual in (("offset", 0.0), ("scale", 1.0), ("rotate", 0.0))
    }
