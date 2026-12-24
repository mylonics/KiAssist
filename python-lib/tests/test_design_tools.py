"""Tests for the tools about what a design does, and for datasheets and calculations."""

from __future__ import annotations

import asyncio
from typing import Any, Dict

from kiassist_utils.mcp_server import in_process_call


def call(tool: str, **arguments: Any) -> Dict[str, Any]:
    return asyncio.run(in_process_call(tool, arguments))


def test_calculate():
    data = call("calculate", kind="divider", inputs={"vref": "0.8V", "vout": "3.3V", "total": "100k"})["data"]
    assert abs(data["results"][0]["error_percent"]) < 1
    assert "There is no calculation" in call("calculate", kind="magic", inputs={})["message"]


def test_datasheet_errors_say_what_to_do(tmp_path):
    message = call("datasheet_read", source="", project_path=str(tmp_path))["message"]
    assert "a web address" in message
