"""Official SDK boundary tests using captured, synthetic remote responses."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
from mcp.types import CallToolResult, Tool
import pytest

from backend.app.config import Settings
from backend.app.model.severance import SeveranceArguments
from backend.app.service import mcp_client
from backend.app.service.mcp_client import MCPServiceError, ShebaoMCPClient


CONTRACT = json.loads((Path(__file__).parent / "fixtures/shebao_contract.json").read_text(encoding="utf-8"))
PROBES = {item["label"]: item for item in CONTRACT["probes"]}
ARGS = {"monthlySalary": 9000, "workMonths": 36, "type": "N", "avgWage": 10000, "taxFreeLimit": 360000}


@pytest.fixture
def sdk_boundary(monkeypatch):
    state = SimpleNamespace(definition=deepcopy(CONTRACT["tool"]), result=deepcopy(PROBES["base"]["result"]),
                            calls=[], delay=0, failure=None, sessions=0)

    @asynccontextmanager
    async def transport(url, *, http_client):
        assert url == "https://www.shebao.org/mcp"
        assert http_client.timeout.read > 0
        yield None, None, lambda: None

    class Session:
        def __init__(self, *args, **kwargs):
            state.sessions += 1
            assert kwargs["read_timeout_seconds"].total_seconds() > 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            if state.failure:
                raise state.failure

        async def list_tools(self):
            return SimpleNamespace(tools=[Tool.model_validate(state.definition)])

        async def call_tool(self, name, *, arguments):
            state.calls.append((name, arguments))
            if state.delay:
                await asyncio.sleep(state.delay)
            return CallToolResult.model_validate(state.result)

    monkeypatch.setattr(mcp_client, "streamable_http_client", transport)
    monkeypatch.setattr(mcp_client, "ClientSession", Session)
    return state


async def test_native_async_sdk_only_sends_parameters_without_a_sync_bridge(sdk_boundary):
    client = ShebaoMCPClient(Settings(shebao_mcp_timeout=2))

    async def caller():
        first = (await client.acalculate(SeveranceArguments(**ARGS)))
        second = (await client.acalculate(SeveranceArguments(**ARGS)))
        assert first == second
        assert first["data"] == PROBES["base"]["result"]["structuredContent"]
        assert first["content"] == [PROBES["base"]["result"]["content"][0]["text"]]

    await caller()
    assert sdk_boundary.sessions == 2
    assert sdk_boundary.calls == [("calculate_severance_pay", ARGS)] * 2


@pytest.mark.parametrize("label,expected", [
    ("base", 27000), ("29months", 22500), ("30months", 27000),
    ("5months", 4500), ("6months", 9000), ("highN", 360000),
    ("equal", 450000), ("notice", 140000), ("2N", 54000), ("N+2", 49000),
])
async def test_captured_remote_results_pass_through_without_local_calculation(sdk_boundary, label, expected):
    probe = PROBES[label]
    sdk_boundary.result = probe["result"]
    result = (await ShebaoMCPClient(Settings()).acalculate(SeveranceArguments(**probe["arguments"])))
    assert result["data"]["grossSeverance"] == expected
    assert result["data"] == probe["result"]["structuredContent"]


@pytest.mark.parametrize("change,code", [
    ("missing_tool", "schema_changed"), ("missing_output_schema", "schema_changed"),
    ("new_required_input", "schema_changed"), ("remote_error", "remote_error"),
    ("no_structured_data", "invalid_result"), ("missing_amount", "invalid_result"),
    ("negative_amount", "invalid_result"), ("unsafe_url", "invalid_result"),
    ("different_input_echo", "invalid_result"),
])
async def test_invalid_or_changed_contract_never_returns_a_calculation(sdk_boundary, change, code):
    if change == "missing_tool":
        sdk_boundary.definition["name"] = "another_tool"
    elif change == "missing_output_schema":
        sdk_boundary.definition.pop("outputSchema")
    elif change == "new_required_input":
        sdk_boundary.definition["inputSchema"]["required"].append("newParameter")
    elif change == "remote_error":
        sdk_boundary.result["isError"] = True
    elif change == "no_structured_data":
        sdk_boundary.result.pop("structuredContent")
    elif change == "missing_amount":
        sdk_boundary.result["structuredContent"].pop("grossSeverance")
    elif change == "negative_amount":
        sdk_boundary.result["structuredContent"]["grossSeverance"] = -1
    elif change == "unsafe_url":
        sdk_boundary.result["structuredContent"]["canonicalUrl"] = "javascript:alert(1)"
    elif change == "different_input_echo":
        sdk_boundary.result["structuredContent"]["taxFreeLimit"] = 999999
    with pytest.raises(MCPServiceError) as error:
        (await ShebaoMCPClient(Settings()).acalculate(SeveranceArguments(**ARGS)))
    assert error.value.code == code


async def test_overall_timeout_cancels_sdk_operation(sdk_boundary):
    sdk_boundary.delay = 1
    with pytest.raises(MCPServiceError) as error:
        (await ShebaoMCPClient(Settings(shebao_mcp_timeout=0.02)).acalculate(SeveranceArguments(**ARGS)))
    assert error.value.code == "timeout"


@pytest.mark.parametrize("failure,code", [
    (httpx.ConnectError("private-provider-text"), "unavailable"),
    (ExceptionGroup("transport", [httpx.ReadTimeout("private-provider-text")]), "timeout"),
    (ExceptionGroup("transport", [MCPServiceError("schema_changed")]), "schema_changed"),
])
async def test_transport_errors_are_classified_and_redacted(sdk_boundary, failure, code):
    sdk_boundary.failure = failure
    with pytest.raises(MCPServiceError) as error:
        (await ShebaoMCPClient(Settings()).acalculate(SeveranceArguments(**ARGS)))
    assert error.value.code == code
    assert "private-provider-text" not in str(error.value)
