"""Native async official MCP SDK over Streamable HTTP; no sync bridge."""

import asyncio
from datetime import timedelta

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JSONSchemaError, SchemaError
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from ..config import Settings
from ..model.severance import SeveranceArguments, SeveranceData


class MCPServiceError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__("Severance MCP service failed")


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, httpx.TimeoutException)) or any(
        _is_timeout(child) for child in getattr(exc, "exceptions", ())
    )


def _domain_error(exc: BaseException) -> MCPServiceError | None:
    if isinstance(exc, MCPServiceError):
        return exc
    return next((found for child in getattr(exc, "exceptions", ()) if (found := _domain_error(child))), None)


class ShebaoMCPClient:
    tool_name = "calculate_severance_pay"

    def __init__(self, settings: Settings):
        self.url = settings.shebao_mcp_url
        self.timeout = settings.shebao_mcp_timeout
        if not 0 < self.timeout <= 120:
            raise ValueError("SHEBAO_MCP_TIMEOUT 必须大于0且不超过120秒")
        if not self.url.startswith(("https://", "http://")):
            raise ValueError("SHEBAO_MCP_URL 必须为 HTTP(S) 地址")

    async def acalculate(self, arguments: SeveranceArguments) -> dict:
        """Discover and validate the current tool before transmitting only its inputs."""
        payload = arguments.model_dump(exclude_none=True)
        try:
            async with asyncio.timeout(self.timeout):
                async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as http:
                    async with streamable_http_client(self.url, http_client=http) as (read, write, _):
                        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=self.timeout)) as session:
                            await session.initialize()
                            discovered = await session.list_tools()
                            definition = next((tool for tool in discovered.tools if tool.name == self.tool_name), None)
                            if definition is None or definition.outputSchema is None:
                                raise MCPServiceError("schema_changed")
                            try:
                                Draft202012Validator(definition.inputSchema).validate(payload)
                            except (JSONSchemaError, SchemaError) as exc:
                                raise MCPServiceError("schema_changed") from exc
                            result = await session.call_tool(self.tool_name, arguments=payload)
                            if result.isError:
                                raise MCPServiceError("remote_error")
                            if not isinstance(result.structuredContent, dict):
                                raise MCPServiceError("invalid_result")
                            try:
                                Draft202012Validator(definition.outputSchema).validate(result.structuredContent)
                                SeveranceData.model_validate(result.structuredContent)
                                for remote_key, input_key in (("taxFreeLimit", "taxFreeLimit"), ("type", "type"),
                                                              ("workMonths", "workMonths"), ("monthlySalary", "monthlySalary"),
                                                              ("localAvgMonthlyWage", "avgWage")):
                                    if remote_key in result.structuredContent and result.structuredContent[remote_key] != payload[input_key]:
                                        raise MCPServiceError("invalid_result")
                            except (JSONSchemaError, SchemaError, ValidationError) as exc:
                                raise MCPServiceError("invalid_result") from exc
                            return {
                                "data": result.structuredContent,
                                "content": [block.text for block in result.content if block.type == "text"],
                            }
        except MCPServiceError:
            raise
        except Exception as exc:
            # SDK transports can wrap network timeouts in ExceptionGroup.
            domain_error = _domain_error(exc)
            raise MCPServiceError(domain_error.code if domain_error else "timeout" if _is_timeout(exc) else "unavailable") from exc

