"""Safe HTTP error responses and redacted exception logging."""

import logging
import sqlite3
import traceback

from dashscope.errors import APITimeoutError as DashScopeTimeoutError
from dashscope.errors import DashScopeError, GatewayTimeoutError
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from openai import APIError, APIStatusError, APITimeoutError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException


logger = logging.getLogger(__name__)


class AttachmentError(HTTPException):
    """仅使用服务端固定的文件校验提示，不携带上游响应或文件正文。"""


class _RedactEmbeddingProviderLog(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # LlamaIndex logs the whole DashScope error response, which may echo input.
        if record.levelno >= logging.ERROR:
            record.msg = "DashScope embedding request failed; provider details omitted"
            record.args = ()
            record.exc_info = None
        return True


logging.getLogger("llama_index.embeddings.dashscope.base").addFilter(_RedactEmbeddingProviderLog())


class CaseNotFoundError(Exception):
    """A requested case is absent from the business database."""


class TurnNotFoundError(Exception):
    """The requested durable turn does not exist."""


class RequestConflictError(Exception):
    """A request ID was already reserved for different input."""


class ClarificationConflictError(Exception):
    """提交的回答不再对应当前暂停点。"""


class EmbeddingServiceError(Exception):
    """The embedding provider returned no usable vector."""


class ModelOutputError(Exception):
    """The chat provider did not return a valid structured answer."""


class KnowledgeServiceError(Exception):
    """Milvus failed or its collection is incompatible; never a normal empty hit."""


def _log_failure(request: Request, exc: Exception, category: str, level: int) -> None:
    route = request.scope.get("route")
    route_path = getattr(route, "path", "<unmatched>")
    traces: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = traceback.extract_tb(current.__traceback__)
        traces.append(f"{type(current).__name__}:")
        traces.extend(f"  {frame.filename}:{frame.lineno} in {frame.name}" for frame in frames)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    # Avoid exc_info and exception text: upstream errors can contain keys or case details.
    logger.log(
        level,
        "request_error category=%s type=%s method=%s route=%s traceback=\n%s",
        category,
        type(exc).__name__,
        request.method,
        route_path,
        "\n".join(traces),
    )


def _response(status_code: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail}, headers=headers)


async def _case_not_found(request: Request, exc: CaseNotFoundError) -> JSONResponse:
    _log_failure(request, exc, "case_not_found", logging.WARNING)
    return _response(404, "案件不存在")


async def _turn_not_found(request: Request, exc: TurnNotFoundError) -> JSONResponse:
    return _response(404, "轮次不存在")


async def _request_conflict(request: Request, exc: RequestConflictError) -> JSONResponse:
    return _response(409, "request_id 已用于不同的请求")


async def _clarification_conflict(request: Request, exc: ClarificationConflictError) -> JSONResponse:
    return _response(409, "待回答问题已更新，请刷新案件后重新提交。")


async def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    _log_failure(request, exc, "invalid_request", logging.WARNING)
    return _response(422, "请求参数无效")


async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    _log_failure(request, exc, "http_error", logging.WARNING if exc.status_code < 500 else logging.ERROR)
    if isinstance(exc, AttachmentError):
        return _response(exc.status_code, str(exc.detail), exc.headers)
    if exc.status_code == 404:
        return _response(404, "资源不存在", exc.headers)
    if exc.status_code == 422:
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail in {"案情不能为空", "消息不能为空", "文本文件无法解码"} else "请求参数无效"
        return _response(422, detail, exc.headers)
    if exc.status_code >= 500:
        return _response(500, "服务暂时不可用")
    return _response(exc.status_code, "请求无法完成", exc.headers)


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, KnowledgeServiceError):
        status_code, detail, category = 503, "Milvus 知识库不可用或集合配置不匹配，请检查检索服务", "milvus"
    elif isinstance(exc, (APITimeoutError, DashScopeTimeoutError, GatewayTimeoutError)) or (
        isinstance(exc, APIStatusError) and exc.status_code in {408, 504}
    ):
        status_code, detail, category = 504, "模型服务响应超时，请稍后重试", "upstream_timeout"
    elif isinstance(exc, (APIError, DashScopeError, EmbeddingServiceError, ModelOutputError)):
        status_code, detail, category = 502, "模型服务暂时不可用，请稍后重试", "upstream_model"
    elif isinstance(exc, (SQLAlchemyError, sqlite3.Error)):
        status_code, detail, category = 500, "数据库暂时不可用，请稍后重试", "database"
    else:
        status_code, detail, category = 500, "服务发生错误，请稍后重试", "internal"
    _log_failure(request, exc, category, logging.ERROR)
    headers = {"X-Turn-ID": exc.turn_id} if hasattr(exc, "turn_id") else None
    return _response(status_code, detail, headers)


async def _catch_unexpected(request: Request, call_next) -> Response:
    try:
        return await call_next(request)
    except Exception as exc:
        # Handle here so Starlette's outer ServerErrorMiddleware cannot re-raise
        # the original exception into server logs with provider or case details.
        return await _unexpected_error(request, exc)


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(CaseNotFoundError, _case_not_found)
    app.add_exception_handler(TurnNotFoundError, _turn_not_found)
    app.add_exception_handler(RequestConflictError, _request_conflict)
    app.add_exception_handler(ClarificationConflictError, _clarification_conflict)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(HTTPException, _http_error)
    app.middleware("http")(_catch_unexpected)
