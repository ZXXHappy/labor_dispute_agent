"""同一个官方 MCP ClientSession，适配 Worker Rights CN 的 stdio 传输。"""

import asyncio
from datetime import timedelta
from pathlib import Path
import os

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JSONSchemaError, SchemaError
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import ValidationError

from ..config import Settings
from ..model.calculation import CalculationInputs, CalculationData, CALCULATION_ISSUES, inputs_for_tool


class MCPServiceError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__("Calculation MCP service failed")


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, httpx.TimeoutException)) or any(
        _is_timeout(child) for child in getattr(exc, "exceptions", ())
    )


def _domain_error(exc: BaseException) -> MCPServiceError | None:
    if isinstance(exc, MCPServiceError):
        return exc
    return next((found for child in getattr(exc, "exceptions", ()) if (found := _domain_error(child))), None)


MCP_TOOLS = {name: "worker_rights." + ("calculate_compensation" if name == "calculate_severance_pay" else name.removeprefix("calculate_")) for name in CALCULATION_ISSUES}


class WorkerRightsMCPClient:
    def __init__(self, settings: Settings):
        self.timeout = settings.worker_rights_mcp_timeout
        if not 0 < self.timeout <= 120:
            raise ValueError("WORKER_RIGHTS_MCP_TIMEOUT 必须大于0且不超过120秒")
        self.parameters = StdioServerParameters(
            command=settings.worker_rights_mcp_command,
            args=["-m", "backend.app.service.worker_rights_server"],
            cwd=str(Path(__file__).resolve().parents[3]),
            env={"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {})},
        )

    async def adiscover(self):
        return await self._request()

    async def acalculate(self, name: str, arguments: CalculationInputs) -> dict:
        from .calculations import prepare_calculation
        if name not in MCP_TOOLS:
            raise MCPServiceError("schema_changed")
        arguments, problem = prepare_calculation(name, inputs_for_tool({"calculation_inputs": arguments.model_dump(mode="json")}, name))
        if problem:
            raise MCPServiceError("invalid_arguments")
        payload = inputs_for_tool({"calculation_inputs": arguments.model_dump(mode="json")}, name)
        data = await self._request(MCP_TOOLS[name], {"input": payload})
        try:
            validated = CalculationData.model_validate(data)
            if validated.capability != name or validated.inputs != payload:
                raise ValueError("计算输入回显不匹配")
        except (ValidationError, ValueError) as exc:
            raise MCPServiceError("invalid_result") from exc
        return {"data": validated.model_dump(mode="json"), "content": []}

    async def acall(self, name: str, arguments: dict) -> dict:
        """CSV 工具供显式数据导入调用，不允许 Agent 自行访问任意路径。"""
        if name not in {"worker_rights.parse_payroll_csv", "worker_rights.parse_attendance_csv"}:
            raise MCPServiceError("schema_changed")
        return await self._request(name, arguments)

    async def _request(self, name=None, payload=None):
        try:
            async with asyncio.timeout(self.timeout):
                async with stdio_client(self.parameters) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=self.timeout)) as session:
                        await session.initialize()
                        discovered = await session.list_tools()
                        if name is None:
                            return [tool.model_dump(exclude_none=True) for tool in discovered.tools]
                        definition = next((tool for tool in discovered.tools if tool.name == name), None)
                        if definition is None or definition.outputSchema is None:
                            raise MCPServiceError("schema_changed")
                        try:
                            Draft202012Validator(definition.inputSchema).validate(payload)
                        except (JSONSchemaError, SchemaError) as exc:
                            raise MCPServiceError("schema_changed") from exc
                        result = await session.call_tool(name, arguments=payload)
                        if result.isError:
                            raise MCPServiceError("remote_error")
                        if not isinstance(result.structuredContent, dict):
                            raise MCPServiceError("invalid_result")
                        try:
                            Draft202012Validator(definition.outputSchema).validate(result.structuredContent)
                        except (JSONSchemaError, SchemaError) as exc:
                            raise MCPServiceError("invalid_result") from exc
                        return result.structuredContent
        except MCPServiceError:
            raise
        except Exception as exc:
            domain_error = _domain_error(exc)
            raise MCPServiceError(domain_error.code if domain_error else "timeout" if _is_timeout(exc) else "unavailable") from exc
