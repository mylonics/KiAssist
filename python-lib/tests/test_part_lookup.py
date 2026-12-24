"""Tests for looking up one part number, with made-up answers of the shops."""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List

import pytest

from kiassist_utils.importer import lcsc_importer, part_lookup, variant_importer
from kiassist_utils.importer.models import FieldSet, ImportedComponent, ImportResult
from kiassist_utils.importer.part_lookup import import_by_part, lookup_part


def _octopart(mpn: str, datasheet: str = "", sku: str = "") -> Dict[str, Any]:
    return {
        "mpn": mpn, "slug": mpn.lower(), "manufacturer": {"name": "Maker"}, "short_description": "A part",
        "best_datasheet": {"url": datasheet} if datasheet else None,
        "sellers": [{"company": {"name": "Digi-Key"}, "offers": [{"sku": sku, "packaging": "Cut Tape"}]}] if sku else [],
    }


def _jlcpcb(mpn: str, lcsc: str, datasheet: str = "") -> Dict[str, Any]:
    return {"lcsc_pn": lcsc, "mpn": mpn, "brand": "Maker", "description": "A part", "package": "SOIC-8", "datasheet": datasheet}


@pytest.fixture
def shops(monkeypatch):
    """What each shop answers, whatever it is asked."""
    answers: Dict[str, Any] = {"octopart": [], "jlcpcb": [], "easyeda": {}, "partners": 0}
    monkeypatch.setattr(part_lookup, "_octopart_search", lambda _query: answers["octopart"])
    monkeypatch.setattr(part_lookup, "jlcpcb_parts", lambda _keyword, *_, **__: answers["jlcpcb"])

    def easyeda(lcsc: str, output_dir: Any) -> ImportResult:
        found = answers["easyeda"].get(lcsc)
        return ImportResult(success=bool(found), component=found, error="" if found else "no such part")

    def partner(*_: Any) -> Any:
        answers["partners"] += 1
        return ([], "") if len(_) == 3 else None

    monkeypatch.setattr(lcsc_importer, "import_lcsc", easyeda)
    monkeypatch.setattr(lcsc_importer, "is_available", lambda: True)
    for name in ("_octopart_cad_models", "_ultralibrarian_search", "_digikey_search"):
        monkeypatch.setattr(part_lookup, name, partner)
    return answers


def _drawn(mpn: str, datasheet: str = "") -> ImportedComponent:
    return ImportedComponent(name=mpn, symbol_sexpr="(symbol)", fields=FieldSet(mpn=mpn, datasheet=datasheet))


def test_octopart_without_a_match(monkeypatch):
    """It answers with null instead of an empty list."""
    answer = io.BytesIO(json.dumps({"data": {"search": {"results": None}}}).encode())
    monkeypatch.setattr(part_lookup.urllib.request, "urlopen", lambda *_, **__: answer)
    monkeypatch.setattr(part_lookup, "_rate_limit", lambda _service: None)
    assert lookup_part("XQZ99887766") == {"found": False}


@pytest.mark.parametrize("listed, wanted, found", [
    (["LM358DR", "LM358"], "lm358", "LM358"),  # the one with this number comes first
    (["LM358DR"], "LM358", "LM358DR"),
    (["NE555"], "LM358", None),
    (["R1"], "R10", None),
    ([], "LM358", None),
])
def test_only_what_was_asked_for_counts(shops, listed: List[str], wanted, found):
    shops["octopart"] = [_octopart(mpn) for mpn in listed]
    shops["jlcpcb"] = [_jlcpcb(mpn, f"C{n}") for n, mpn in enumerate(listed, 1)]
    assert lookup_part(wanted).get("mpn") == found
    assert part_lookup._jlcpcb_search(wanted).get("mpn") == found


def test_number_of_a_shop(shops):
    shops["octopart"] = [_octopart("LM358DR", sku="296-1014-1-ND")]
    assert lookup_part("296-1014-1-ND")["mpn"] == "LM358DR"
    assert lookup_part("296-9999-1-ND") == {"found": False}


def test_a_part_that_nobody_knows_is_not_found(shops):
    shops["jlcpcb"] = [_jlcpcb("NE555", "C5")]  # JLCPCB always lists something
    shops["easyeda"]["C5"] = _drawn("NE555")
    result = import_by_part(mpn="XQZ99887766")
    assert not result.success and result.component is None
    assert "No part with the number XQZ99887766" in result.error
    variant = variant_importer.variant_import_by_part("resistor", "XQZ99887766")
    assert not variant.success and variant.error == result.error


def test_the_same_part_on_another_reel_is_said(shops):
    shops["jlcpcb"] = [_jlcpcb("LM358DR", "C5")]
    shops["easyeda"]["C5"] = _drawn("LM358DR")
    result = import_by_part(mpn="LM358")
    assert result.success and "There is no part with exactly the number LM358. This is LM358DR." in result.warnings
    assert not any("exactly" in warning for warning in import_by_part(mpn="LM358DR").warnings)


@pytest.mark.parametrize("octopart, expected", [
    ("https://www.ti.com/lit/ds/lm358.pdf", "https://www.ti.com/lit/ds/lm358.pdf"),
    ("http://datasheet.octopart.com/LM358DR.pdf", "http://datasheet.octopart.com/LM358DR.pdf"),
    ("https://octopart.com/opatz8j6/c1?t=A4fpp1TbdjJMB1hJmvXEYf0", "https://www.lcsc.com/datasheet/C5.pdf"),
    ("", "https://www.lcsc.com/datasheet/C5.pdf"),
])
def test_datasheet_is_a_pdf(shops, octopart, expected):
    shops["octopart"] = [_octopart("LM358DR", octopart)]
    shops["jlcpcb"] = [_jlcpcb("LM358DR", "C5", "https://www.lcsc.com/datasheet/C5.pdf")]
    shops["easyeda"]["C5"] = _drawn("LM358DR", "https://item.szlcsc.com/5.html")
    for number in ({"mpn": "LM358DR"}, {"mpn": "LM358DR", "lcsc": "C5"}):
        assert import_by_part(**number).component.fields.datasheet == expected


def test_partners_are_only_asked_when_wanted(shops):
    shops["jlcpcb"] = [_jlcpcb("LM358DR", "C5")]
    shops["easyeda"]["C5"] = _drawn("LM358DR")
    assert import_by_part(lcsc="C5", partners=False).success and shops["partners"] == 0
    assert import_by_part(lcsc="C5").success and shops["partners"] > 0
