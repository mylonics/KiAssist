"""Tests for paging oversized tool results."""

from __future__ import annotations

import json

import pytest

from kiassist_utils.context.tool_results import ToolResultPager


def _symbols(count: int) -> dict:
    return {"status": "ok", "data": {
        "path": "/p/a.kicad_sch",
        "symbols": [{"reference": f"R{i}", "value": "10k", "footprint": "R_0603"} for i in range(count)],
    }}


def _collect(pager: ToolResultPager, text: str):
    """Follow the paging notes to the end and return every record."""
    first = json.loads(text)
    page = first["_pages"][0]
    node = first
    for part in page["path"].split("."):
        node = node[part]
    items = list(node) if isinstance(node, list) else node
    while page["next_offset"] is not None:
        reply = pager.page(page["result_id"], page["path"], page["next_offset"])
        assert reply["status"] == "ok"
        assert reply["_pages"][0]["next_offset"] != page["next_offset"], "paging must make progress"
        page = reply["_pages"][0]
        if isinstance(items, dict):
            items.update(reply["data"])
        else:
            items += reply["data"]
    return items


def test_small_results_are_untouched():
    pager = ToolResultPager(1_000)
    assert json.loads(pager.fit(_symbols(3))) == _symbols(3)
    assert pager.fit("plain text") == "plain text"


@pytest.mark.parametrize("limit", [1_000, 4_000])
def test_list_keeps_whole_records_and_counts(limit):
    pager = ToolResultPager(limit)
    text = pager.fit(_symbols(300))
    assert len(text) <= limit
    shown = json.loads(text)
    assert shown["status"] == "ok" and shown["data"]["path"] == "/p/a.kicad_sch"
    records = shown["data"]["symbols"]
    assert records == _symbols(300)["data"]["symbols"][:len(records)]
    page = shown["_pages"][0]
    assert page["path"] == "data.symbols"
    assert (page["offset"], page["returned"], page["total"]) == (0, len(records), 300)
    # A model gave a list without its last lines although the numbers said so.
    assert page["note"].startswith(f"{300 - len(records)} more are not shown. Get them with tool_result_page")
    last = pager.page(page["result_id"], page["path"], 299)["_pages"][0]
    assert last["next_offset"] is None and "note" not in last
    assert _collect(pager, text) == _symbols(300)["data"]["symbols"]


def test_mapping_is_paged_by_entry_even_when_keys_contain_dots():
    nets = {f"/PSU.A/net{i}": [f"R{i}.1", f"C{i}.2"] for i in range(200)}
    pager = ToolResultPager(1_500)
    text = pager.fit({"status": "ok", "data": {"nets": nets}})
    assert len(text) <= 1_500
    assert _collect(pager, text) == nets


@pytest.mark.parametrize("body", ["line of text\n" * 900, "x" * 9_000, 'quote " and \\ slash ' * 500])
def test_long_text_is_paged_to_the_end(body):
    pager = ToolResultPager(2_000)
    text = pager.fit(body)
    assert len(text) <= 2_000
    assert _collect(pager, text) == body


def test_two_large_lists_are_both_paged():
    data = {"bom": [{"ref": f"R{i}", "v": "x" * 20} for i in range(200)],
            "libs": [{"nick": f"lib{i}", "path": "y" * 20} for i in range(200)]}
    pager = ToolResultPager(3_000)
    text = pager.fit({"status": "ok", "data": data})
    assert len(text) <= 3_000
    assert {p["path"] for p in json.loads(text)["_pages"]} == {"data.bom", "data.libs"}


def test_record_larger_than_a_page_is_outlined_and_reachable():
    huge = {"reference": "U1", "pins": [{"number": str(i), "name": f"P{i}"} for i in range(400)]}
    rows = [huge, {**huge, "reference": "U2"}, {**huge, "reference": "U3"}]
    pager = ToolResultPager(1_500)
    text = pager.fit({"status": "ok", "data": {"symbols": rows}})
    assert len(text) <= 1_500
    shown = json.loads(text)
    assert shown["data"]["symbols"][0] == {"reference": "U1", "pins": "<list of 400>"}
    page = shown["_pages"][0]
    assert page["next_offset"] == 1 and "data.symbols.0" in page["note"]
    record = pager.page(page["result_id"], "data.symbols.0")
    assert record["_pages"][0]["total"] == 2  # the record's own fields
    pins = pager.page(page["result_id"], "data.symbols.0.pins")
    assert pins["_pages"][0]["total"] == 400 and pins["data"][0] == {"number": "0", "name": "P0"}


def test_json_text_is_paged_like_the_data_it_holds():
    pager = ToolResultPager(1_000)
    page = json.loads(pager.fit(json.dumps(_symbols(300))))["_pages"][0]
    assert page["path"] == "data.symbols"


def test_bad_page_requests_explain_themselves():
    pager = ToolResultPager(1_000, keep=1)
    old = json.loads(pager.fit(_symbols(300)))["_pages"][0]["result_id"]
    new = json.loads(pager.fit(_symbols(300)))["_pages"][0]["result_id"]
    assert "Run the tool again" in pager.page(old, "data.symbols")["message"]
    assert pager.page(new, "data.nothing")["status"] == "error"
    assert pager.page(new, "data.symbols", 9_999)["data"] == []
