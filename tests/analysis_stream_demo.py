"""Real configured providers with an isolated case DB and test-only stream gates.

Root PowerShell: uv run python -m tests.analysis_stream_demo --port 8010
Uses the existing law collection read-only, and serves frontend/dist.
"""

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException
from fastapi.staticfiles import StaticFiles
import uvicorn

from backend.app.config import Settings
from backend.app.dependencies import services
from backend.app.main import app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--mcp-fixture", action="store_true", help="Use captured MCP responses for card regression only")
    args = parser.parse_args()
    state = {"mode": "normal", "graph_executions": [], "analysis_generations": 0, "preview_chunks": 0,
             "mcp": "captured_fixture" if args.mcp_fixture else "real_service"}
    if args.mcp_fixture:
        from backend.app.service.mcp_client import ShebaoMCPClient
        from tests.test_severance import RemoteStub
        async def captured(self, arguments):
            return await RemoteStub().acalculate(arguments)
        ShebaoMCPClient.acalculate = captured
    gate = asyncio.Event()
    gate.set()
    Path(".uv-cache").mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="analysis-stream-", dir=".uv-cache") as folder:
        settings = replace(Settings(), case_db_path=Path(folder).resolve() / "cases.sqlite3")

        @asynccontextmanager
        async def lifespan(application):
            async with services(settings) as resources:
                application.state.services = resources
                analyzer = resources[2]
                original_run, original_stream = analyzer.run_turn, analyzer._stream_analysis

                async def counted(*args, **kwargs):
                    state["graph_executions"].append({"case_id": args[0], "turn_id": kwargs.get("turn_id")})
                    return await original_run(*args, **kwargs)

                async def streamed(prompt, sink, **kwargs):
                    state["analysis_generations"] += 1
                    mode = state["mode"]
                    first = True

                    async def observed(text):
                        nonlocal first
                        state["preview_chunks"] += 1
                        await sink(text)
                        if first:
                            first = False
                            if mode == "pause":
                                await gate.wait()
                            elif mode == "fail":
                                await asyncio.sleep(1)
                                raise RuntimeError("test interruption after visible analysis")
                    return await original_stream(prompt, observed, **kwargs)

                analyzer.run_turn, analyzer._stream_analysis = counted, streamed
                try:
                    yield
                finally:
                    gate.set()
                    del application.state.services

        @app.get("/__test__/stream", include_in_schema=False)
        async def control(mode: str | None = None):
            if mode is not None:
                if mode not in {"normal", "pause", "fail"}:
                    raise HTTPException(400)
                state["mode"] = mode
                gate.clear() if mode == "pause" else gate.set()
            return {**state, "case_db_path": str(settings.case_db_path), "chat_model": settings.chat_model}

        app.router.lifespan_context = lifespan
        app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="analysis-stream-demo-ui")
        uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
