"""Tests for ``part_lookup`` and ``part_import`` MCP tools.

External HTTP services (Octopart, JLCPCB, EasyEDA) are mocked; these tests
must run hermetically with no network access.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any, Dict
from unittest import mock

import pytest

from kiassist_utils.importer import models as importer_models, part_lookup
from kiassist_utils.importer.models import (
    FieldSet,
    ImportedComponent,
    ImportMethod,
    ImportResult,
)
from kiassist_utils.mcp_server import in_process_call


def _call(tool: str, **kwargs: Any) -> Dict[str, Any]:
    return asyncio.run(in_process_call(tool, kwargs))


# ---------------------------------------------------------------------------
# part_lookup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [
    {"data": {"search": {"results": None}}}, {"data": {"search": None}}, {"data": None}, {"errors": []},
])
def test_octopart_has_nothing(monkeypatch, answer):
    monkeypatch.setattr(part_lookup, "_rate_limit", lambda service: None)
    monkeypatch.setattr(part_lookup.urllib.request, "urlopen", lambda *_, **__: io.BytesIO(json.dumps(answer).encode()))
    assert part_lookup.lookup_part("ZV52Q8-33") == {"found": False}


def test_octopart_leaves_out_what_it_does_not_know(monkeypatch):
    part = {"mpn": "LM75B", "sellers": [{"company": None, "offers": None}, {"company": {"name": "LCSC"}, "offers": None}]}
    monkeypatch.setattr(part_lookup, "_octopart_search", lambda query: [part])
    found = part_lookup.lookup_part("LM75B")
    assert found["mpn"] == "LM75B" and found["sellers"] == {}


class TestPartLookup:
    def test_rejects_empty_query(self):
        result = _call("part_lookup", query="")
        assert result["status"] == "error"

    def test_mpn_query_uses_octopart(self):
        fake_octo = {
            "found": True,
            "mpn": "STM32F103C8T6",
            "manufacturer": "STMicroelectronics",
            "description": "ARM Cortex-M3 MCU",
            "datasheet": "https://example.com/ds.pdf",
            "digikey_pn": "497-6063-1-ND",
            "lcsc_pn": "C8734",
            "mouser_pn": "511-STM32F103C8T6",
            "sellers": {},
            "slug": "stmicroelectronics-stm32f103c8t6",
        }
        with mock.patch(
            "kiassist_utils.importer.part_lookup.lookup_part",
            return_value=fake_octo,
        ) as m, mock.patch(
            "kiassist_utils.importer.part_lookup.jlcpcb_parts",
            return_value=[
                {"lcsc_pn": "C1", "mpn": "STM32F103C8T6TR", "stock": 5},
                {"lcsc_pn": "C8734", "mpn": "STM32F103C8T6", "stock": 1234, "basic": True, "price_breaks": []},
            ],
        ):
            result = _call("part_lookup", query="STM32F103C8T6")
        assert result["status"] == "ok"
        assert result["data"]["mpn"] == "STM32F103C8T6"
        assert result["data"]["stock"] == 1234  # of this part, not of the first one listed
        assert result["data"]["digikey_pn"] == "497-6063-1-ND"
        m.assert_called_once_with("STM32F103C8T6")

    def test_what_the_model_gets_of_the_shops(self):
        """Not their long addresses, and a word on where a datasheet is found when none is named."""
        part = {
            "found": True, "mpn": "LM358DR", "datasheet": "",
            "sellers": {"mouser": {"sku": "595-LM358DR", "stock": 5, "click_url": "https://octopart.com/click/track?" + "x" * 300}},
        }
        with mock.patch("kiassist_utils.importer.part_lookup.lookup_part", return_value=part), \
                mock.patch("kiassist_utils.importer.part_lookup.jlcpcb_parts", return_value=[]):
            found = _call("part_lookup", query="LM358DR")["data"]
        assert found["sellers"] == {"mouser": {"sku": "595-LM358DR", "stock": 5}}
        assert "datasheet_read" in found["note"] and "LM358DR" in found["note"]
        assert "click_url" in part["sellers"]["mouser"]  # what is kept of the search stays as it is

    def test_lcsc_query_resolves_via_jlcpcb_first(self):
        fake_jlc = {
            "found": True,
            "mpn": "STM32F103C8T6",
            "brand": "STMicroelectronics",
            "description": "MCU",
            "datasheet": "https://example.com/ds.pdf",
            "package": "LQFP-48",
            "stock": 0,
        }
        fake_octo = {
            "found": True,
            "mpn": "STM32F103C8T6",
            "manufacturer": "STMicroelectronics",
            "description": "ARM Cortex-M3 MCU",
            "datasheet": "https://example.com/ds.pdf",
            "digikey_pn": "497-6063-1-ND",
            "lcsc_pn": "",
            "mouser_pn": "",
            "sellers": {},
        }
        with mock.patch(
            "kiassist_utils.importer.part_lookup._jlcpcb_search",
            return_value=fake_jlc,
        ) as jlc_m, mock.patch(
            "kiassist_utils.importer.part_lookup.lookup_part",
            return_value=fake_octo,
        ) as oc_m:
            result = _call("part_lookup", query="C8734")
        assert result["status"] == "ok"
        assert result["data"]["found"] is True
        assert result["data"]["mpn"] == "STM32F103C8T6"
        # Octopart lookup was called with the MPN resolved by JLCPCB,
        # never with the raw "C8734".
        jlc_m.assert_called_once_with("C8734")
        oc_m.assert_called_once_with("STM32F103C8T6")
        # LCSC PN should be carried through even though Octopart didn't return one.
        assert result["data"]["lcsc_pn"] == "C8734"
        assert result["data"]["stock"] == 0  # none left is worth saying

    def test_lcsc_query_falls_back_to_jlcpcb_only(self):
        fake_jlc = {
            "found": True,
            "mpn": "OBSCUREPART",
            "brand": "Obscure",
            "description": "weird",
            "datasheet": "",
            "package": "",
        }
        with mock.patch(
            "kiassist_utils.importer.part_lookup._jlcpcb_search",
            return_value=fake_jlc,
        ), mock.patch(
            "kiassist_utils.importer.part_lookup.lookup_part",
            return_value={"found": False},
        ):
            result = _call("part_lookup", query="C99999")
        assert result["status"] == "ok"
        d = result["data"]
        assert d["found"] is True
        assert d["mpn"] == "OBSCUREPART"
        assert d["lcsc_pn"] == "C99999"

    def test_stock_of_another_part_is_not_reported(self):
        with mock.patch(
            "kiassist_utils.importer.part_lookup.lookup_part", return_value={"found": True, "mpn": "ABC123"},
        ), mock.patch(
            "kiassist_utils.importer.part_lookup.jlcpcb_parts",
            return_value=[{"lcsc_pn": "C5", "mpn": "ABC124", "stock": 9}],
        ):
            assert _call("part_lookup", query="ABC123")["data"] == {"found": True, "mpn": "ABC123"}

    def test_lcsc_query_not_found(self):
        with mock.patch(
            "kiassist_utils.importer.part_lookup._jlcpcb_search",
            return_value={"found": False},
        ):
            result = _call("part_lookup", query="C0000000")
        assert result["status"] == "ok"
        assert result["data"]["found"] is False


# ---------------------------------------------------------------------------
# part_import
# ---------------------------------------------------------------------------


class TestPartImport:
    def test_rejects_no_identifier(self):
        result = _call("part_import")
        assert result["status"] == "error"

    def test_rejects_path_traversal_in_fp_dir(self, tmp_path: Path):
        result = _call(
            "part_import",
            mpn="STM32",
            target_fp_lib_dir="../escape.pretty",
        )
        assert result["status"] == "error"
        assert "traversal" in result["message"]

    def test_dry_run_returns_lookup_only(self):
        # Neither a project nor a library was named, so nothing is saved.
        fake_component = ImportedComponent(
            name="STM32F103C8T6",
            fields=FieldSet(
                mpn="STM32F103C8T6",
                manufacturer="STMicroelectronics",
                lcsc_pn="C8734",
                digikey_pn="497-6063-1-ND",
                datasheet="https://example.com/ds.pdf",
            ),
            symbol_sexpr="(symbol ...)",
            footprint_sexpr="(footprint ...)",
            import_method=ImportMethod.LCSC,
        )
        fake_result = ImportResult(
            success=True, component=fake_component, warnings=["test warning"]
        )
        with mock.patch(
            "kiassist_utils.importer.part_lookup.import_by_part",
            return_value=fake_result,
        ), mock.patch(
            "kiassist_utils.importer.part_library.save_part"
        ) as save:
            result = _call("part_import", mpn="STM32F103C8T6")
        assert result["status"] == "ok"
        assert result["data"]["success"] is True
        assert result["data"]["mpn"] == "STM32F103C8T6"
        assert "test warning" in result["data"]["warnings"]
        save.assert_not_called()
        assert "lib_id" not in result["data"]

    def test_warns_when_the_footprint_lacks_pads(self):
        component = ImportedComponent(
            name="X1",
            fields=FieldSet(mpn="X1"),
            symbol_sexpr=(
                '(symbol "X1" (symbol "X1_1_1"'
                ' (pin passive line (at 0 0 0) (length 1) (name "A") (number "1"))'
                ' (pin passive line (at 0 2 0) (length 1) (name "B") (number "2"))))'
            ),
            footprint_sexpr='(footprint "X1" (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))',
            import_method=ImportMethod.LCSC,
        )
        found = ImportResult(success=True, component=component, warnings=[])
        with mock.patch("kiassist_utils.importer.part_lookup.import_by_part", return_value=found):
            result = _call("part_import", mpn="X1")
        assert any("no pad for pin 2" in w for w in result["data"]["warnings"]), result

    @staticmethod
    def _import(name: str = "STM32F103C8T6", pads: str = '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))', **where):
        part = ImportedComponent(
            name=name, fields=FieldSet(mpn=name, manufacturer="ST"), import_method=ImportMethod.LCSC,
            symbol_sexpr=(
                f'(symbol "{name}" (property "Reference" "U" (at 0 0 0)) (symbol "{name}_1_1"'
                ' (pin passive line (at 0 0 0) (length 1) (name "A") (number "1"))))'
            ),
            footprint_sexpr=f'(footprint "{name}" (layer "F.Cu") {pads})',
        )
        with mock.patch(
            "kiassist_utils.importer.part_lookup.import_by_part", return_value=ImportResult(success=True, component=part),
        ):
            return _call("part_import", mpn=name, **where)

    def test_writes_to_target_libraries(self, tmp_path: Path):
        targets = {
            "target_sym_lib": str(tmp_path / "imports.kicad_sym"), "target_fp_lib_dir": str(tmp_path / "imports.pretty"),
        }
        data = self._import(**targets)["data"]
        assert data["success"] is True
        assert data["lib_id"] == data["footprint"] == "imports:STM32F103C8T6"
        assert Path(data["symbol_path"]).is_file() and Path(data["footprint_path"]).is_file()
        # The name to place is the one that it was saved under.
        assert self._import(**targets)["data"]["lib_id"] == "imports:STM32F103C8T6_2"

    def test_saves_into_the_project(self, tmp_path: Path):
        project = tmp_path / "psu.kicad_pro"
        project.write_text("{}")
        data = self._import(project_path=str(project))["data"]
        assert data["lib_id"] == "kiassist_parts:STM32F103C8T6" and data["warnings"] == []
        assert "${KIPRJMOD}/RemoteLibrary/symbols/kiassist_parts.kicad_sym" in (tmp_path / "sym-lib-table").read_text()
        again = self._import(project_path=str(tmp_path))["data"]
        assert again["already_there"] is True and again["lib_id"] == data["lib_id"]

    def test_mixed_parts_are_not_saved(self, tmp_path: Path):
        result = self._import("X2", pads='(pad "7" smd rect (at 0 0) (size 1 1))', project_path=str(tmp_path))
        assert result["status"] == "error" and "Nothing was saved" in result["message"]

    def test_lookup_failure_propagates(self):
        fake_result = ImportResult(
            success=False, component=None, error="No data found", warnings=[]
        )
        with mock.patch(
            "kiassist_utils.importer.part_lookup.import_by_part",
            return_value=fake_result,
        ):
            result = _call("part_import", mpn="DOES_NOT_EXIST")
        assert result["status"] == "ok"
        assert result["data"]["success"] is False
        assert result["data"]["error"] == "No data found"
