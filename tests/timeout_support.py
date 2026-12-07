"""Local HTTP provider for transport deadline tests; never imported by production."""

import asyncio
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

from backend.app.model.workflow import LegalAnalysisDraft, TurnUnderstanding
from tests.test_workflow import ScriptedModel


class SlowProvider:
    def __init__(self):
        self.mode = "normal"
        self.delay = 1.0
        self.calls = []
        self.release = threading.Event()

    def respond(self, path, body):
        if path.endswith("/mcp"):
            self.calls.append(("mcp", body))
            self.release.wait(self.delay)
            return {}
        if path.endswith("/chat/completions"):
            prompt = body["messages"][-1]["content"]
            payload = json.loads(prompt.split("\n", 1)[1])
            stage = "choose_tools" if "tools" in body else "understand" if "已有事实" in payload else "analyze"
            self.calls.append((stage, body))
            if self.mode == "llm" and stage == "analyze":
                self.release.wait(self.delay)
            if stage == "choose_tools":
                content = ""
            else:
                schema = TurnUnderstanding if stage == "understand" else LegalAnalysisDraft
                result = asyncio.run(ScriptedModel().with_structured_output(schema, method="json_mode").ainvoke(prompt))
                content = result.model_dump_json()
            return {"id": "controlled", "object": "chat.completion", "created": 1, "model": body["model"],
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}
        if path.endswith("/reranks"):
            self.calls.append(("rerank", body))
            if self.mode == "rerank":
                self.release.wait(self.delay)
            return {"results": [{"index": i, "relevance_score": 1 / (i + 1)} for i in range(len(body["documents"]))]}
        self.calls.append(("embedding", body))
        if self.mode == "embedding":
            self.release.wait(self.delay)
        return {"request_id": "controlled", "output": {"embeddings": [
            {"text_index": i, "embedding": [float(v + 1) for v in hashlib.sha256(text.encode()).digest()[:8]]}
            for i, text in enumerate(body["input"]["texts"])
        ]}, "usage": {"total_tokens": 1}}


@contextmanager
def slow_provider():
    state = SlowProvider()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = json.dumps(state.respond(self.path, body), ensure_ascii=False).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(result)))
                self.end_headers()
                self.wfile.write(result)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # The actual SDK closed its timed-out socket.

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        state.release.set()
        server.shutdown()
        server.server_close()
        thread.join()
