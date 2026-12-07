"""Qianwen's documented OpenAI-compatible rerank endpoint, configured independently."""

import httpx
from pydantic import BaseModel, Field, StrictInt, ValidationError

from ..config import Settings


class Rank(BaseModel):
    index: StrictInt
    relevance_score: float = Field(ge=0, le=1, allow_inf_nan=False)


class Ranks(BaseModel):
    results: list[Rank]


class Reranker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.async_client: httpx.AsyncClient | None = None

    async def arank(self, query: str, documents: list[str]) -> tuple[list[int] | None, str | None]:
        s = self.settings
        if not s.rerank_url or not s.rerank_model:
            return None, "not_configured"
        if self.async_client is None:
            raise RuntimeError("Async rerank client must be opened by the application lifespan")
        try:
            response = await self.async_client.post(
                s.rerank_url, headers={"Authorization": f"Bearer {s.api_key}"},
                json={"model": s.rerank_model, "query": query, "documents": documents, "top_n": len(documents)},
                timeout=s.rerank_timeout,
            )
            return self._parse(response, len(documents))
        except httpx.TimeoutException:
            return None, "timeout"
        except httpx.HTTPStatusError:
            return None, "http_error"
        except httpx.RequestError:
            return None, "network_error"
        except (ValidationError, ValueError, TypeError):
            return None, "invalid_response"

    @staticmethod
    def _parse(response: httpx.Response, count: int) -> tuple[list[int] | None, str | None]:
        response.raise_for_status()
        ranks = Ranks.model_validate(response.json()).results
        indexes = [item.index for item in ranks]
        if len(indexes) != count or set(indexes) != set(range(count)):
            return None, "invalid_indexes"
        if any(a.relevance_score < b.relevance_score for a, b in zip(ranks, ranks[1:])):
            return None, "invalid_scores"
        return indexes, None

    def rank(self, query: str, documents: list[str]) -> tuple[list[int] | None, str | None]:
        s = self.settings
        if not s.rerank_url or not s.rerank_model:
            return None, "not_configured"
        try:
            response = httpx.post(
                s.rerank_url, headers={"Authorization": f"Bearer {s.api_key}"},
                json={"model": s.rerank_model, "query": query, "documents": documents, "top_n": len(documents)},
                timeout=s.rerank_timeout,
            )
            return self._parse(response, len(documents))
        except httpx.TimeoutException:
            return None, "timeout"
        except httpx.HTTPStatusError:
            return None, "http_error"
        except httpx.RequestError:
            return None, "network_error"
        except (ValidationError, ValueError, TypeError):
            return None, "invalid_response"
