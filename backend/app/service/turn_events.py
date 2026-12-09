"""SSE encoding and display names for actual graph nodes."""

import json
from contextvars import ContextVar
from collections.abc import Awaitable, Callable
from pydantic_core import from_json


# Per graph execution, inherited by graph tasks; never stored in a Checkpoint.
analysis_preview: ContextVar[Callable[[str], Awaitable[None]] | None] = ContextVar("analysis_preview", default=None)


class AnalysisJSONPreview:
    """Library-parsed root analysis, with append-only preview guarantees.

    pydantic-core accepts duplicate keys. Once the root document is complete,
    stdlib pairs preserve them for rejection, including identical duplicates.
    Final document/schema validation remains the workflow's responsibility.
    """

    def __init__(self):
        self.raw = ""
        self.sent = ""
        self.closed = False

    def feed(self, chunk: str) -> str:
        self.raw += chunk
        if not self.raw.strip():
            return ""
        partial = from_json(self.raw, allow_partial="trailing-strings")
        if not isinstance(partial, dict):
            return ""
        try:
            pairs = json.loads(self.raw, object_pairs_hook=list)
        except json.JSONDecodeError:
            pass  # Root not complete; strict final validation still follows.
        else:
            if sum(key == "analysis" for key, _ in pairs) > 1:
                raise ValueError("Duplicate analysis field")
        value = partial.get("analysis")
        if not isinstance(value, str):
            if self.sent or self.closed:
                raise ValueError("Analysis preview changed type")
            return ""
        if not value.startswith(self.sent) or (self.closed and value != self.sent):
            raise ValueError("Analysis preview changed after emission")
        # Unlike trailing-strings, True omits an unfinished string value.
        complete = from_json(self.raw, allow_partial=True)
        if "analysis" in complete:
            if complete["analysis"] != value:
                raise ValueError("Analysis preview overwritten by duplicate field")
            self.closed = True
        delta = value[len(self.sent):]
        self.sent = value
        return delta


NODE_LABELS = {
    "prepare_execution": "更新任务计划",
    "retrieve_query": "检索争议点证据",
    "merge_retrieval": "合并法律证据",
    "analyze_issue": "分析争议点与法律前提",
    "execute_tool": "执行任务工具",
    "synthesize": "综合案件法律意见",
    "blocked": "任务受阻，保留已完成结果",
    "understand": "整理案情",
    "await_input": "等待补充必要事实",
    "retrieve": "检索与重排",
    "choose_tools": "选择工具",
    "tools": "执行工具",
    "collect_tools": "整理工具结果",
    "analyze": "生成分析",
    "record": "保存对话",
}


def encode_event(event: dict) -> str:
    return f"id: {event['id']}\nevent: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
