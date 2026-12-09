"""Milvus 知识库管理、检索和完整条文查询。"""

import json
import logging
import math
from pathlib import Path
import time

from langchain_core.embeddings import Embeddings
from langchain_core.documents import Document
from pydantic import PrivateAttr
from dashscope import TextEmbedding
from dashscope.errors import APITimeoutError as DashScopeTimeoutError
from llama_index.embeddings.dashscope import DashScopeEmbedding as _DashScopeEmbedding
from requests.exceptions import Timeout as RequestsTimeout
from pymilvus import AnnSearchRequest, AsyncMilvusClient, DataType, Function, FunctionType, MilvusClient, RRFRanker

from ..config import Settings
from ..exceptions import EmbeddingServiceError, KnowledgeServiceError
from .rerank import Reranker
from .law_parser import normalize_law_name


class DashScopeEmbedding(_DashScopeEmbedding):
    """Retain LlamaIndex batching, forwarding deadlines to the official SDK.

    The locked adapter ignores constructor timeout kwargs and nests its helper
    kwargs in the model payload. Override only synchronous text request hooks.
    """

    request_timeout: float = 30
    _usage: list = PrivateAttr(default_factory=list)

    def _request(self, texts: list[str], text_type: str) -> list[list[float]]:
        try:
            response = TextEmbedding.call(
                model=self.model_name, input=texts, api_key=self._api_key,
                text_type=text_type, request_timeout=self.request_timeout,
            )
        except RequestsTimeout as exc:
            raise DashScopeTimeoutError("Embedding request timed out") from exc
        if response.status_code != 200:
            if response.status_code in {408, 504}:
                raise DashScopeTimeoutError("Embedding request timed out")
            error = EmbeddingServiceError("Embedding provider error")
            error.status_code = response.status_code
            raise error
        self._usage.append({"texts": len(texts), "usage": dict(getattr(response, "usage", None) or {}),
                            "request_id": getattr(response, "request_id", None)})
        vectors = [None] * len(texts)
        for item in response.output["embeddings"]:
            vectors[item["text_index"]] = item["embedding"]
        return vectors

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._request([query], "query")[0]

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._request([text], self._text_type)[0]

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return self._request(texts, self._text_type)


class BailianEmbeddings(Embeddings):
    """Keep the existing LlamaIndex DashScope embedding implementation."""

    def __init__(self, model_name: str, api_key: str, timeout: float = 30):
        # text-embedding-v3 accepts at most 10 texts per synchronous request.
        self.client = DashScopeEmbedding(
            model_name=model_name,
            api_key=api_key,
            embed_batch_size=10,
            request_timeout=timeout,
        )

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = self.client.get_text_embedding_batch(texts)
        if len(vectors) != len(texts) or any(not vector for vector in vectors):
            raise EmbeddingServiceError
        return vectors

    def embed_query(self, text: str) -> list[float]:
        vector = self.client.get_query_embedding(text)
        if not vector:
            raise EmbeddingServiceError
        return vector




V4_FIELDS = ["chunk_id", "law_id", "provision_id", "part", "law_name", "short_title", "law_type",
             "article_number", "article_index", "unit_kind", "text", "region_level", "province", "city",
             "source_url", "source_file"]
V4_LENGTHS = {"chunk_id": 64, "law_id": 128, "provision_id": 64, "law_name": 1024,
              "short_title": 1024, "law_type": 128, "article_number": 128, "unit_kind": 32,
              "text": 65535, "region_level": 16, "province": 128, "city": 128,
              "source_url": 2048, "source_file": 512}


def region_filter(province: str | None = None, city: str | None = None) -> str:
    from .legal_corpus import PROVINCES
    if not province:
        if city:
            raise ValueError("城市过滤必须提供规范省名")
        return 'region_level == "national"'
    if province not in PROVINCES:
        raise ValueError("省名不规范")
    provincial = f'(region_level == "provincial" and province == {json.dumps(province)})'
    expression = f'(region_level == "national" or {provincial}'
    if city:
        expression += f' or (region_level == "municipal" and province == {json.dumps(province)} and city == {json.dumps(city)} )'
    return expression + ")"


class V4KnowledgeBase:
    """有效父文档按需从 MySQL 恢复，复用原生 Milvus 异步混合检索。"""
    OUTPUT_FIELDS = V4_FIELDS

    @staticmethod
    def _db(operation, **kwargs):
        try:
            return operation(**kwargs)
        except Exception as exc:
            raise KnowledgeServiceError("Milvus操作失败，请检查服务连接与集合配置") from exc

    def _query(self, expression: str, fields: list[str] | None = None) -> list[dict]:
        # Iterator avoids Milvus' offset+limit window and returns all matching parts.
        iterator = self._db(self.client.query_iterator, collection_name=self.collection, filter=expression,
                            output_fields=fields or self.OUTPUT_FIELDS, batch_size=500,
                            timeout=self.settings.milvus_timeout, consistency_level="Strong")
        rows = []
        try:
            while batch := self._db(iterator.next):
                rows.extend(batch)
        finally:
            self._db(iterator.close)
        return rows

    def _check_vectors(self, vectors: list[list[float]], expected: int) -> None:
        if len(vectors) != expected or any(len(v) != self.settings.embedding_dimension
                                         or not all(math.isfinite(x) for x in v) for v in vectors):
            raise EmbeddingServiceError("实际嵌入维度与配置/集合不匹配，未写入或检索")


    def __init__(self, settings: Settings, root: Path = Path("data/legal_v4"), *, create: bool = False):
        from .legal_corpus import read_json, is_approved
        settings.validate()
        self.settings, self.root, self.collection = settings, root, settings.milvus_collection
        if self.collection == "labor_law_v3_1024":
            raise ValueError("新版组件禁止写入旧集合")
        self.build = read_json(root / "storage.json")
        self.generation = self.build["generation"]
        if self.build.get("parent_backend") != "mysql" or self.build.get("database") != settings.legal_mysql_database:
            raise ValueError("父文档数据库配置与本批次不一致")
        if self.build["collection"] != self.collection or self.build["dimension"] != settings.embedding_dimension or self.build["model"] != settings.embedding_model:
            raise ValueError("审核批次、集合或模型不一致")
        self.embeddings = BailianEmbeddings(settings.embedding_model, settings.api_key, settings.embedding_timeout)
        self.reranker = Reranker(settings)
        self.client = self._db(MilvusClient, uri=settings.milvus_uri, token=settings.milvus_token, timeout=settings.milvus_timeout)
        identity = json.dumps({"schema": 4, "generation": self.generation, "model": settings.embedding_model,
                               "dimension": settings.embedding_dimension}, sort_keys=True)
        if not self._db(self.client.has_collection, collection_name=self.collection, timeout=settings.milvus_timeout):
            if not create:
                self.close()
                raise KnowledgeServiceError("新版集合尚未建成")
            schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False, description=identity)
            for name, maximum in V4_LENGTHS.items():
                options = {"enable_analyzer": True, "analyzer_params": {"type": "chinese"}} if name == "text" else {}
                schema.add_field(name, DataType.VARCHAR, max_length=maximum, is_primary=name == "chunk_id", **options)
            for name in ["part", "article_index"]:
                schema.add_field(name, DataType.INT64)
            schema.add_field("dense", DataType.FLOAT_VECTOR, dim=settings.embedding_dimension)
            schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
            schema.add_function(Function(name="text_bm25", input_field_names=["text"], output_field_names=["sparse"], function_type=FunctionType.BM25))
            indexes = MilvusClient.prepare_index_params()
            indexes.add_index("dense", index_type="FLAT", metric_type="COSINE")
            indexes.add_index("sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
            self._db(self.client.create_collection, collection_name=self.collection, schema=schema, index_params=indexes,
                     consistency_level="Strong", timeout=settings.milvus_timeout)
        actual = self._db(self.client.describe_collection, collection_name=self.collection, timeout=settings.milvus_timeout)
        fields = {f["name"]: f for f in actual["fields"]}
        if (actual["description"] != identity or set(fields) != set(V4_FIELDS + ["dense", "sparse"])
                or fields["dense"]["params"]["dim"] != settings.embedding_dimension
                or not fields["chunk_id"].get("is_primary")
                or fields["text"]["params"].get("analyzer_params") != '{"type":"chinese"}'
                or not any(f.get("type") == FunctionType.BM25 for f in actual.get("functions", []))):
            self.close()
            raise KnowledgeServiceError("新版 Schema 或语料批次不匹配")
        self._db(self.client.load_collection, collection_name=self.collection, timeout=settings.milvus_timeout)
        # 只缓存法规名称；完整父文档始终按需从 MySQL 批量读取。
        self.names = {}
        self.city_provinces = {}
        for law in read_json(root / "catalog.json")["laws"]:
            if is_approved(law):
                if law.get("city"):
                    self.city_provinces[law["city"]] = law["province"]
                for name in [law["raw_metadata"]["title"], law["raw_metadata"].get("short_title", "")]:
                    self.names[normalize_law_name(name)] = law["raw_metadata"]["title"]

    def close(self):
        if hasattr(self, "client"):
            self.client.close()

    async def aopen(self, workers, http_client):
        from .legal_storage import legal_engine
        self.workers = workers
        self.reranker.async_client = http_client
        self.parent_engine = legal_engine(self.settings)
        self.async_client = AsyncMilvusClient(uri=self.settings.milvus_uri, token=self.settings.milvus_token,
                                               timeout=self.settings.milvus_timeout)
        try:
            await self.async_client.load_collection(self.collection, timeout=self.settings.milvus_timeout)
        except Exception as exc:
            await self.async_client.close()
            await self.parent_engine.dispose()
            raise KnowledgeServiceError("Milvus async initialization failed") from exc

    async def aclose(self):
        try:
            await self.async_client.close()
        finally:
            await self.parent_engine.dispose()

    async def check_ready(self):
        from sqlalchemy import func, select
        from .legal_storage import provisions, verified_corpus
        generation, _, parents, chunks = await self.workers.run(verified_corpus, self.root)
        audit = json.loads((self.root / "persistence_audit.json").read_text("utf-8"))
        if (self.build.get("status") != "accepted" or generation != self.generation
                or audit.get("generation") != generation
                or audit.get("all_records_equal") is not True or audit.get("pilot") is not False
                or audit.get("parents") != len(parents) or audit.get("chunks") != len(chunks)
                or self.settings.embedding_model != "text-embedding-v3"
                or self.settings.embedding_dimension != 1024):
            raise KnowledgeServiceError("知识库尚未通过同批次全量验收或模型配置不符")
        async with self.parent_engine.connect() as conn:
            counts = (await conn.execute(select(provisions.c.generation, func.count()).group_by(provisions.c.generation))).all()
        actual = await self.async_client.get_collection_stats(self.collection, timeout=self.settings.milvus_timeout)
        if counts != [(generation, len(parents))] or actual["row_count"] != len(chunks):
            raise KnowledgeServiceError("知识库存储数量或审核批次不一致")

    def _search_params(self, query, vector, k, province, city):
        s = self.settings
        expression = region_filter(province, city)
        common = dict(collection_name=self.collection, output_fields=self.OUTPUT_FIELDS,
                      timeout=s.milvus_timeout, consistency_level="Strong")
        requests = [AnnSearchRequest([vector], "dense", {"metric_type": "COSINE"}, max(k, s.dense_candidates), expr=expression),
                    AnnSearchRequest([query], "sparse", {"metric_type": "BM25"}, max(k, s.sparse_candidates), expr=expression)]
        return expression, common, requests

    async def _achildren(self, query, k, province=None, city=None, trace=None):
        region_filter(province, city)
        vector = await self.workers.run(self.embeddings.embed_query, query)
        self._check_vectors([vector], 1)
        expr, common, reqs = self._search_params(query, vector, k, province, city)
        try:
            if self.settings.retrieval_strategy == "dense":
                hits = (await self.async_client.search(data=[vector], anns_field="dense", filter=expr,
                        search_params={"metric_type": "COSINE"}, limit=k, **common))[0]
            else:
                hits = (await self.async_client.hybrid_search(reqs=reqs, ranker=RRFRanker(k=self.settings.rrf_k), limit=k, **common))[0]
        except Exception as exc:
            raise KnowledgeServiceError("新版异步子块检索失败") from exc
        indexes, reason = await self.reranker.arank(query, [h["entity"]["text"] for h in hits]) if hits and self.settings.retrieval_strategy == "hybrid_rerank" else (None, None)
        return self._ranked_children(hits, indexes, reason, trace)

    @staticmethod
    def _ranked_children(hits, indexes, reason, trace):
        if trace is not None:
            trace.update(child_candidates=len(hits), rrf_ids=[h["entity"]["chunk_id"] for h in hits],
                         rerank_indexes=indexes, fallback_reason=reason)
        if reason:
            logging.getLogger(__name__).warning("rerank_fallback reason=%s candidates=%d", reason, len(hits))
        ordered = [hits[i] for i in indexes] if indexes is not None else hits
        return [Document(page_content=h["entity"]["text"], metadata=h["entity"]) for h in ordered]

    def search(self, query, limit=5, *, province=None, city=None, context_chars=12000):
        raise RuntimeError("新版 MySQL 知识库使用 asearch；不跨事件循环共享异步连接池")

    def search_with_trace(self, query, limit=5, *, province=None, city=None, context_chars=12000):
        raise RuntimeError("新版 MySQL 知识库使用 asearch_with_trace")

    async def asearch_with_trace(self, query, limit=5, *, province=None, city=None, context_chars=12000):
        from .legal_storage import recover_parents
        trace = {}
        if not query.strip() or limit <= 0:
            return [], trace
        started = time.perf_counter()
        children = await self._achildren(query, min(200, max(self.settings.fusion_candidates, limit * 4)), province, city, trace)
        ids = list(dict.fromkeys(child.metadata["provision_id"] for child in children))
        parents = await recover_parents(self.parent_engine, ids, self.generation)
        result = self._budget(parents[:limit], context_chars)
        trace.update(parent_candidates=len(parents), latency_ms=round((time.perf_counter() - started) * 1000, 2))
        return result, trace

    async def asearch(self, query, limit=5, *, province=None, city=None, context_chars=12000):
        return (await self.asearch_with_trace(query, limit, province=province, city=city, context_chars=context_chars))[0]

    async def acandidate_provisions(self, query, limit=5, *, province=None, city=None):
        """复用同一子块检索；批量规划先合并父 ID，再统一恢复完整条文。"""
        trace = {}
        children = await self._achildren(query, min(200, max(self.settings.fusion_candidates, limit * 4)), province, city, trace)
        ids = list(dict.fromkeys(child.metadata["provision_id"] for child in children))
        return ids[:limit], trace

    async def arecover_provisions(self, ids, *, province=None, city=None):
        from .legal_storage import recover_parents
        region_filter(province, city)
        parents = await recover_parents(self.parent_engine, ids, self.generation)
        # 缓存和批量恢复同样不能扩大子块检索使用的地域。
        return [self._parent_item(doc) for doc in parents if doc.metadata["region_level"] == "national"
                or province and doc.metadata.get("province") == province and (
                    doc.metadata["region_level"] == "provincial" or city and doc.metadata.get("city") == city)]

    @staticmethod
    def _budget(parents, maximum):
        result, used = [], 0
        for doc in parents:
            if used + len(doc.page_content) <= maximum:
                result.append(V4KnowledgeBase._parent_item(doc))
                used += len(doc.page_content)
        return result

    @staticmethod
    def _parent_item(doc):
        m = doc.metadata
        return {**m, "id": m["provision_id"], "text": doc.page_content, "article_label": m["label"],
                "source_type": "legal", "pages": []}

    def article_sources(self, law_name, article_number, source_file=None):
        raise RuntimeError("新版 MySQL 知识库使用 aarticle_sources")

    def get_article(self, law_name, article_number, source_file=None):
        raise RuntimeError("新版 MySQL 知识库使用 aget_article")

    async def aarticle_sources(self, law_name, article_number, source_file=None, *, province=None, city=None):
        from .legal_storage import exact_parents
        title = self.names.get(normalize_law_name(law_name))
        if not title:
            return []
        docs = await exact_parents(self.parent_engine, self.generation, title, article_number, source_file,
                                   province=province, city=city)
        return [self._parent_item(doc) for doc in docs]

    async def aget_article(self, law_name="", article_number="", source_file=None, *, provision_id=None, province=None, city=None):
        if provision_id:
            from sqlalchemy import select
            from .legal_storage import provisions, parent_document, sql_region
            async with self.parent_engine.connect() as conn:
                row = (await conn.execute(select(provisions).where(provisions.c.provision_id == provision_id,
                       provisions.c.generation == self.generation, sql_region(province, city)))).mappings().first()
            return self._parent_item(parent_document(row)) if row else None
        rows = await self.aarticle_sources(law_name, article_number, source_file, province=province, city=city)
        if not rows:
            return None
        return rows[0]


# Existing application imports use this name; there is only one implementation.
KnowledgeBase = V4KnowledgeBase
