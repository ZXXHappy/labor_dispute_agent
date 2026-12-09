"""官方 SDK stdio 边界、输入输出契约、超时及历史只读兼容。"""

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
from backend.app.model.calculation import CalculationInputs, inputs_for_tool
from backend.app.service import mcp_client
from backend.app.service.mcp_client import MCPServiceError, WorkerRightsMCPClient
from backend.app.service.worker_rights_server import mcp, calculate_capability


ARGS = {"scenario": "N", "start_date": "2023-01-01", "end_date": "2026-01-01", "average_monthly_wage": 9000,
        "local_average_monthly_wage": 10000, "minimum_monthly_wage": 2500, "standard_context": "固定测试标准"}


@pytest.fixture
async def sdk_boundary(monkeypatch):
    definition = next(tool for tool in await mcp.list_tools() if tool.name == "worker_rights.calculate_compensation")
    inputs = CalculationInputs(**ARGS)
    data = calculate_capability("calculate_severance_pay", inputs).model_dump(mode="json")
    state = SimpleNamespace(definition=definition.model_dump(exclude_none=True), result={"structuredContent": data, "content": [], "isError": False},
                            calls=[], delay=0, failure=None, sessions=0)

    @asynccontextmanager
    async def transport(parameters):
        assert parameters.args == ["-m", "backend.app.service.worker_rights_server"]
        yield None, None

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

    monkeypatch.setattr(mcp_client, "stdio_client", transport)
    monkeypatch.setattr(mcp_client, "ClientSession", Session)
    return state


async def test_native_async_sdk_only_sends_parameters_without_a_sync_bridge(sdk_boundary):
    client = WorkerRightsMCPClient(Settings(worker_rights_mcp_timeout=2))
    first = await client.acalculate("calculate_severance_pay", CalculationInputs(**ARGS))
    second = await client.acalculate("calculate_severance_pay", CalculationInputs(**ARGS))
    assert first == second and first["data"]["amount"] == 27000
    assert sdk_boundary.sessions == 2
    payload = inputs_for_tool({"calculation_inputs": ARGS}, "calculate_severance_pay")
    assert sdk_boundary.calls == [("worker_rights.calculate_compensation", {"input": payload})] * 2


@pytest.mark.parametrize("change,code", [
    ("missing_tool", "schema_changed"), ("missing_output_schema", "schema_changed"),
    ("new_required_input", "schema_changed"), ("remote_error", "remote_error"),
    ("no_structured_data", "invalid_result"), ("missing_amount", "invalid_result"),
    ("negative_amount", "invalid_result"), ("wrong_capability", "invalid_result"),
    ("different_input_echo", "invalid_result"), ("different_revision", "invalid_result"),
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
        sdk_boundary.result["structuredContent"].pop("amount")
    elif change == "negative_amount":
        sdk_boundary.result["structuredContent"]["amount"] = -1
    elif change == "wrong_capability":
        sdk_boundary.result["structuredContent"]["capability"] = "calculate_unpaid_wages"
    elif change == "different_input_echo":
        sdk_boundary.result["structuredContent"]["inputs"]["average_monthly_wage"] = 999999
    elif change == "different_revision":
        sdk_boundary.result["structuredContent"]["upstream_revision"] = "unknown"
    with pytest.raises(MCPServiceError) as error:
        await WorkerRightsMCPClient(Settings()).acalculate("calculate_severance_pay", CalculationInputs(**ARGS))
    assert error.value.code == code


async def test_overall_timeout_cancels_sdk_operation(sdk_boundary):
    sdk_boundary.delay = 1
    with pytest.raises(MCPServiceError) as error:
        await WorkerRightsMCPClient(Settings(worker_rights_mcp_timeout=.02)).acalculate("calculate_severance_pay", CalculationInputs(**ARGS))
    assert error.value.code == "timeout"


@pytest.mark.parametrize("failure,code", [
    (httpx.ConnectError("private-provider-text"), "unavailable"),
    (ExceptionGroup("transport", [httpx.ReadTimeout("private-provider-text")]), "timeout"),
    (ExceptionGroup("transport", [MCPServiceError("schema_changed")]), "schema_changed"),
])
async def test_transport_errors_are_classified_and_redacted(sdk_boundary, failure, code):
    sdk_boundary.failure = failure
    with pytest.raises(MCPServiceError) as error:
        await WorkerRightsMCPClient(Settings()).acalculate("calculate_severance_pay", CalculationInputs(**ARGS))
    assert error.value.code == code and "private-provider-text" not in str(error.value)


def test_stored_shebao_results_remain_readable_without_registering_a_shebao_client():
    from backend.app.schema.case import SeveranceToolResponse
    contract = json.loads((Path(__file__).parent / "fixtures/shebao_contract.json").read_text("utf-8"))
    for probe in contract["probes"]:
        if probe["arguments"].get("workMonths", 0) <= 0:
            continue
        old = {"name": "calculate_severance_pay", "tool_call_id": "historical", "result": {
            "status": "ok", "source": "china-shebao-mcp", "arguments": probe["arguments"],
            "data": probe["result"]["structuredContent"], "content": [], "minimum_wage": 1,
            "standard_context": "历史结果", "limitations": []}}
        assert SeveranceToolResponse.model_validate(old).result.source == "china-shebao-mcp"
    assert not hasattr(mcp_client, "ShebaoMCPClient")
