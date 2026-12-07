"""法规文件读取、共用法条解析、检索块入库和完整条文查询。"""

from dataclasses import dataclass
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import time
import unicodedata

from docx import Document as DocxDocument
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from dashscope import TextEmbedding
from dashscope.errors import APITimeoutError as DashScopeTimeoutError
from llama_index.embeddings.dashscope import DashScopeEmbedding as _DashScopeEmbedding
from requests.exceptions import Timeout as RequestsTimeout
from pypdf import PdfReader
from pymilvus import AnnSearchRequest, AsyncMilvusClient, DataType, Function, FunctionType, MilvusClient, RRFRanker

from ..config import Settings
from ..exceptions import EmbeddingServiceError, KnowledgeServiceError
from .rerank import Reranker
from .blocking import BlockingIO


SUPPORTED_SUFFIXES = {".pdf", ".docx", ".txt"}
NUMERAL = r"[〇零一二三四五六七八九十百千万两0-9０-９]+"
# A heading must begin a line. Inline mentions and a wrapped
# "第三条规定……" citation must not become a new article.
ARTICLE_RE = re.compile(
    rf"(?m)^[ \t\u3000]*第[ \t\u3000]*(?P<main>{NUMERAL})[ \t\u3000]*条"
    rf"(?:[ \t\u3000]*之[ \t\u3000]*(?P<suffix>{NUMERAL}))?"
    r"(?![ \t\u3000]*之)(?!(?:规定|的规定|所述|所列|明确|指出|要求))"
)
PARAGRAPH_BREAK_RE = re.compile(r"\n[ \t\u3000]*\n|\n(?=[ \u3000]{2,})")


@dataclass(frozen=True)
class TextSpan:
    start: int
    end: int
    page: int | None


@dataclass(frozen=True)
class Article:
    number: str
    text: str
    page_spans: tuple[TextSpan, ...]

    @property
    def pages(self) -> list[int]:
        return sorted({span.page for span in self.page_spans if span.page is not None})


class DashScopeEmbedding(_DashScopeEmbedding):
    """Retain LlamaIndex batching, forwarding deadlines to the official SDK.

    The locked adapter ignores constructor timeout kwargs and nests its helper
    kwargs in the model payload. Override only synchronous text request hooks.
    """

    request_timeout: float = 30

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
            raise EmbeddingServiceError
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


def _join_text(parts: list[tuple[str, int | None]], separator: str) -> tuple[str, tuple[TextSpan, ...]]:
    text_parts: list[str] = []
    spans: list[TextSpan] = []
    offset = 0
    for raw, page in parts:
        content = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not content:
            continue
        if text_parts:
            text_parts.append(separator)
            offset += len(separator)
        text_parts.append(content)
        spans.append(TextSpan(offset, offset + len(content), page))
        offset += len(content)
    return "".join(text_parts), tuple(spans)


def decode_txt(raw: bytes, filename: str) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{filename}: 无法解码（已尝试 utf-8-sig、gb18030）")


def read_source(path: Path) -> tuple[str, tuple[TextSpan, ...]]:
    """按扩展名读取；PDF 保留每页在拼接文本中的位置。"""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"{path.name}: 不支持的格式 {suffix or '(无扩展名)'}")
    try:
        if suffix == ".pdf":
            pages = [(page.extract_text() or "", number) for number, page in enumerate(PdfReader(path).pages, 1)]
            text, spans = _join_text(pages, "\n")
        elif suffix == ".docx":
            paragraphs = [(paragraph.text, None) for paragraph in DocxDocument(path).paragraphs]
            text, spans = _join_text(paragraphs, "\n\n")
        else:
            text, spans = _join_text([(decode_txt(path.read_bytes(), path.name), None)], "")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"{path.name}: {suffix[1:].upper()} 读取失败：{exc}") from exc
    if not text.strip():
        raise ValueError(f"{path.name}: 提取不到正文；扫描版 PDF 请先 OCR")
    return text, spans


def normalize_article_number(value: str) -> str:
    value = unicodedata.normalize("NFKC", value.strip())
    match = re.fullmatch(
        rf"(?:第[ \t\u3000]*)?(?P<main>{NUMERAL})(?:[ \t\u3000]*条)?"
        rf"(?:[ \t\u3000]*之[ \t\u3000]*(?P<suffix>{NUMERAL}))?",
        value,
    )
    if not match:
        return value
    main = match.group("main")
    suffix = match.group("suffix")
    return main + (f"之{suffix}" if suffix else "")


def article_label(number: str) -> str:
    main, _, suffix = number.partition("之")
    return f"第{main}条" + (f"之{suffix}" if suffix else "")


def normalize_law_name(value: str) -> str:
    """Match common short names while keeping different laws and versions distinct."""
    value = unicodedata.normalize("NFKC", value).strip().strip("《》")
    value = re.sub(r"\.(?:pdf|docx|txt)$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[_-]\d{8}$", "", value)
    return "".join(value.removeprefix("中华人民共和国").split())


def _number_key(value: str) -> str:
    """Compare Arabic and Chinese article numbers without changing stored labels."""
    def integer(text: str) -> str:
        if text.isdigit():
            return str(int(text))
        digits = dict(zip("零〇一二三四五六七八九两", [0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2]))
        units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
        total, current = 0, 0
        for char in text:
            if char in digits:
                current = digits[char]
            elif char in units:
                total += (current or 1) * units[char]
                current = 0
            else:
                return text
        return str(total + current)
    return "之".join(integer(part) for part in normalize_article_number(value).split("之"))


def parse_articles(text: str, spans: tuple[TextSpan, ...]) -> list[Article]:
    """三种来源共用的法条解析器。只有行首标题才开始新条文。"""
    matches = list(ARTICLE_RE.finditer(text))
    articles: list[Article] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        raw = text[match.start() : end]
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw.rstrip())
        start_pos = match.start() + leading
        end_pos = match.start() + trailing
        article_spans = tuple(
            TextSpan(max(span.start, start_pos) - start_pos, min(span.end, end_pos) - start_pos, span.page)
            for span in spans
            if span.start < end_pos and span.end > start_pos
        )
        main = unicodedata.normalize("NFKC", match.group("main"))
        suffix = match.group("suffix")
        number = main + ("之" + unicodedata.normalize("NFKC", suffix) if suffix else "")
        articles.append(Article(number, text[start_pos:end_pos], article_spans))
    return articles


def _pages_in_range(article: Article, start: int, end: int) -> list[int]:
    return sorted({span.page for span in article.page_spans if span.page is not None and span.start < end and span.end > start})


def _chunks(article: Article, max_chars: int) -> list[tuple[str, list[int]]]:
    if len(article.text) <= max_chars:
        return [(article.text, article.pages)]
    boundaries = list(PARAGRAPH_BREAK_RE.finditer(article.text))
    ranges: list[tuple[int, int]] = []
    start = 0
    for boundary in boundaries:
        ranges.append((start, boundary.start()))
        start = boundary.end()
    ranges.append((start, len(article.text)))
    paragraphs = [
        (article.text[start:end].strip(), _pages_in_range(article, start, end))
        for start, end in ranges
        if article.text[start:end].strip()
    ]
    chunks: list[tuple[str, list[int]]] = []
    current: list[str] = []
    current_pages: set[int] = set()
    length = 0
    for paragraph, pages in paragraphs:
        if current and length + len(paragraph) + 2 > max_chars:
            chunks.append(("\n\n".join(current), sorted(current_pages)))
            current, current_pages, length = [], set(), 0
        current.append(paragraph)
        current_pages.update(pages)
        length += len(paragraph) + 2
    if current:
        chunks.append(("\n\n".join(current), sorted(current_pages)))
    return chunks


def split_source_articles(path: Path, max_chars: int = 2200) -> list[Document]:
    text, spans = read_source(path)
    articles = parse_articles(text, spans)
    if not articles:
        raise ValueError(f"{path.name}: 未识别到法条标题（如“第一条”）")
    documents: list[Document] = []
    for article in articles:
        pages = article.pages
        for part, (chunk, chunk_pages) in enumerate(_chunks(article, max_chars), 1):
            metadata: dict[str, str | int] = {
                "law_name": path.stem,
                "article_number": article.number,
                "source_file": path.name,
                "source_type": path.suffix.lower().lstrip("."),
                "pages": ",".join(map(str, chunk_pages)),
                "part": part,
            }
            if pages:
                metadata["start_page"] = pages[0]
                metadata["end_page"] = pages[-1]
            if part == 1:
                metadata["full_text"] = article.text
            documents.append(Document(page_content=chunk, metadata=metadata))
    return documents


class KnowledgeBase:
    OUTPUT_FIELDS = ["pk", "text", "law_name", "article_number", "source_file", "source_type",
                     "pages", "part", "start_page", "end_page", "full_text"]

    def __init__(self, settings: Settings):
        settings.validate()
        self.settings = settings
        self.embeddings = BailianEmbeddings(settings.embedding_model, settings.api_key, settings.embedding_timeout)
        self.reranker = Reranker(settings)
        self.collection = settings.milvus_collection
        self.client = self._db(MilvusClient, uri=settings.milvus_uri, token=settings.milvus_token,
                               timeout=settings.milvus_timeout)
        identity = json.dumps({"schema": 1, "model": settings.embedding_model,
                               "dimension": settings.embedding_dimension}, sort_keys=True)
        if not self._db(self.client.has_collection, collection_name=self.collection, timeout=settings.milvus_timeout):
            schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False, description=identity)
            schema.add_field("pk", DataType.VARCHAR, is_primary=True, max_length=64)
            schema.add_field("text", DataType.VARCHAR, max_length=65535, enable_analyzer=True,
                             analyzer_params={"type": "chinese"})
            schema.add_field("dense", DataType.FLOAT_VECTOR, dim=settings.embedding_dimension)
            schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
            for name, length in (("law_name", 1024), ("source_file", 1024), ("source_type", 8),
                                 ("article_number", 128), ("law_key", 1024), ("number_key", 128),
                                 ("full_text", 65535)):
                schema.add_field(name, DataType.VARCHAR, max_length=length)
            schema.add_field("pages", DataType.JSON)
            schema.add_field("part", DataType.INT64)
            schema.add_field("start_page", DataType.INT64, nullable=True)
            schema.add_field("end_page", DataType.INT64, nullable=True)
            schema.add_function(Function(name="text_bm25", input_field_names=["text"],
                                         output_field_names=["sparse"], function_type=FunctionType.BM25))
            indexes = MilvusClient.prepare_index_params()
            indexes.add_index("dense", index_type="FLAT", metric_type="COSINE")
            indexes.add_index("sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
            self._db(self.client.create_collection, collection_name=self.collection, schema=schema,
                     index_params=indexes, consistency_level="Strong", timeout=settings.milvus_timeout)
        actual = self._db(self.client.describe_collection, collection_name=self.collection, timeout=settings.milvus_timeout)
        fields = {field["name"]: field for field in actual["fields"]}
        if (actual.get("description") != identity or actual.get("auto_id")
                or fields.get("dense", {}).get("params", {}).get("dim") != settings.embedding_dimension
                or fields.get("dense", {}).get("type") != DataType.FLOAT_VECTOR
                or not fields.get("pk", {}).get("is_primary")
                or fields.get("text", {}).get("params", {}).get("analyzer_params") != '{"type":"chinese"}'
                or not any(function.get("type") == FunctionType.BM25
                           and function.get("input_field_names") == ["text"]
                           and function.get("output_field_names") == ["sparse"] for function in actual.get("functions", []))
                or not set(self.OUTPUT_FIELDS + ["sparse", "law_key", "number_key"]).issubset(fields)):
            self.client.close()
            raise KnowledgeServiceError("Milvus集合与嵌入模型/维度/结构不匹配，请使用新集合并重新入库")
        self._db(self.client.load_collection, collection_name=self.collection, timeout=settings.milvus_timeout)

    @staticmethod
    def _db(operation, **kwargs):
        try:
            return operation(**kwargs)
        except Exception as exc:
            raise KnowledgeServiceError("Milvus操作失败，请检查服务连接与集合配置") from exc

    def close(self) -> None:
        self.client.close()

    async def aopen(self, workers: BlockingIO, http_client) -> None:
        self.workers = workers
        self.reranker.async_client = http_client
        self.async_client = AsyncMilvusClient(uri=self.settings.milvus_uri, token=self.settings.milvus_token,
                                               timeout=self.settings.milvus_timeout)
        try:
            await self.async_client.load_collection(self.collection, timeout=self.settings.milvus_timeout)
        except Exception as exc:
            await self.async_client.close()
            raise KnowledgeServiceError("Milvus异步连接初始化失败") from exc

    async def aclose(self) -> None:
        await self.async_client.close()

    async def aarticle_sources(self, law_name: str, article_number: str, source_file: str | None = None) -> list[dict]:
        return await self.workers.run(self.article_sources, law_name, article_number, source_file)

    async def aget_article(self, law_name: str, article_number: str, source_file: str | None = None) -> dict | None:
        return await self.workers.run(self.get_article, law_name, article_number, source_file)

    async def asearch(self, query: str, limit: int = 5) -> list[dict]:
        if limit <= 0 or not query.strip():
            return []
        s = self.settings
        # The locked DashScope adapter's async methods call synchronous SDK code.
        vector = await self.workers.run(self.embeddings.embed_query, query)
        self._check_vectors([vector], 1)
        common = dict(collection_name=self.collection, output_fields=self.OUTPUT_FIELDS,
                      timeout=s.milvus_timeout, consistency_level="Strong")
        try:
            if s.retrieval_strategy == "dense":
                hits = (await self.async_client.search(data=[vector], anns_field="dense",
                        search_params={"metric_type": "COSINE"}, limit=max(limit, s.dense_candidates), **common))[0]
            else:
                requests = [AnnSearchRequest([vector], "dense", {"metric_type": "COSINE"}, s.dense_candidates),
                            AnnSearchRequest([query], "sparse", {"metric_type": "BM25"}, s.sparse_candidates)]
                hits = (await self.async_client.hybrid_search(reqs=requests, ranker=RRFRanker(k=s.rrf_k),
                        limit=s.fusion_candidates, **common))[0]
        except Exception as exc:
            raise KnowledgeServiceError("Milvus异步检索失败，请检查服务连接与集合配置") from exc
        if s.retrieval_strategy == "hybrid_rerank" and hits:
            documents = [f"{hit['entity']['law_name']} {article_label(hit['entity']['article_number'])}\n{hit['entity']['text']}" for hit in hits]
            indexes, reason = await self.reranker.arank(query, documents)
            if indexes is None:
                logging.getLogger(__name__).warning("rerank_fallback reason=%s candidates=%d", reason, len(hits))
            else:
                hits = [hits[index] for index in indexes]
        return [self._item(hit["entity"]) for hit in hits[:limit]]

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

    def ingest_file(self, path: Path, max_chars: int = 2200) -> int:
        docs = split_source_articles(path, max_chars=max_chars)
        rows = []
        for i, doc in enumerate(docs):
            meta = doc.metadata
            rows.append({
                "pk": hashlib.sha256(f"{path.name}:{i}:{doc.page_content}".encode()).hexdigest(),
                "text": doc.page_content, "law_name": meta["law_name"], "article_number": meta["article_number"],
                "source_file": path.name, "source_type": meta["source_type"],
                "law_key": normalize_law_name(meta["law_name"]), "number_key": _number_key(meta["article_number"]),
                "pages": [int(p) for p in meta["pages"].split(",") if p], "part": meta["part"],
                "start_page": meta.get("start_page"), "end_page": meta.get("end_page"),
                "full_text": meta.get("full_text", ""),
            })
        # VARCHAR limits are UTF-8 bytes, not Python characters. Never truncate law text.
        limits = {"text": 65535, "full_text": 65535, "law_name": 1024, "source_file": 1024,
                  "source_type": 8, "article_number": 128, "law_key": 1024, "number_key": 128}
        for row in rows:
            for field, maximum in limits.items():
                if len(row[field].encode("utf-8")) > maximum:
                    raise ValueError(f"{path.name}: {field}超过Milvus的UTF-8字节上限{maximum}，原数据未清理")
        vectors = self.embeddings.embed_documents([doc.page_content for doc in docs])
        self._check_vectors(vectors, len(rows))
        for row, vector in zip(rows, vectors):
            row["dense"] = vector
        old = self._query("source_file == " + json.dumps(path.name, ensure_ascii=False), ["pk"])
        for start in range(0, len(rows), 100):
            self._db(self.client.upsert, collection_name=self.collection, data=rows[start:start + 100],
                     timeout=self.settings.milvus_timeout)
        new_ids = {row["pk"] for row in rows}
        obsolete = [row["pk"] for row in old if row["pk"] not in new_ids]
        for start in range(0, len(obsolete), 500):
            self._db(self.client.delete, collection_name=self.collection, ids=obsolete[start:start + 500],
                     timeout=self.settings.milvus_timeout)
        return len(rows)

    def search(self, query: str, limit: int = 5) -> list[dict]:
        return self._search(query, limit, diagnostics=False)[0]

    def search_with_trace(self, query: str, limit: int = 5) -> tuple[list[dict], dict]:
        """Evaluation diagnostics; extra route queries are excluded from latency_ms."""
        return self._search(query, limit, diagnostics=True)

    def _search(self, query: str, limit: int, diagnostics: bool) -> tuple[list[dict], dict]:
        s = self.settings
        trace = {"requested_strategy": s.retrieval_strategy, "executed_strategy": s.retrieval_strategy,
                 "fallback_reason": None, "dense": [], "bm25": [], "rrf": [], "rerank": []}
        if limit <= 0 or not query.strip():
            return [], trace
        start = time.perf_counter()
        vector = self.embeddings.embed_query(query)
        self._check_vectors([vector], 1)
        dense_limit = max(limit, s.dense_candidates) if s.retrieval_strategy == "dense" else s.dense_candidates
        common = dict(collection_name=self.collection, output_fields=self.OUTPUT_FIELDS,
                      timeout=s.milvus_timeout, consistency_level="Strong")
        if s.retrieval_strategy == "dense":
            hits = self._db(self.client.search, data=[vector], anns_field="dense",
                            search_params={"metric_type": "COSINE"}, limit=dense_limit, **common)[0]
            trace["dense"] = self._hit_trace(hits)
        else:
            requests = [AnnSearchRequest([vector], "dense", {"metric_type": "COSINE"}, s.dense_candidates),
                        AnnSearchRequest([query], "sparse", {"metric_type": "BM25"}, s.sparse_candidates)]
            hits = self._db(self.client.hybrid_search, reqs=requests, ranker=RRFRanker(k=s.rrf_k),
                            limit=s.fusion_candidates, **common)[0]
            trace["rrf"] = self._hit_trace(hits)
        if s.retrieval_strategy == "hybrid_rerank" and hits:
            documents = [f"{hit['entity']['law_name']} {article_label(hit['entity']['article_number'])}\n{hit['entity']['text']}" for hit in hits]
            indexes, reason = self.reranker.rank(query, documents)
            if indexes is None:
                trace.update(executed_strategy="hybrid", fallback_reason=reason)
                logging.getLogger(__name__).warning("rerank_fallback reason=%s candidates=%d", reason, len(hits))
            else:
                hits = [hits[index] for index in indexes]
                trace["rerank"] = self._hit_trace(hits)
                trace["rerank_indexes"] = indexes
        trace["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
        result = [self._item(hit["entity"]) for hit in hits[:limit]]
        if diagnostics and s.retrieval_strategy != "dense":
            diagnostic_start = time.perf_counter()
            for field, data, metric, count, key in (("dense", vector, "COSINE", s.dense_candidates, "dense"),
                                                   ("sparse", query, "BM25", s.sparse_candidates, "bm25")):
                route = self._db(self.client.search, data=[data], anns_field=field,
                                 search_params={"metric_type": metric}, limit=count, **common)[0]
                trace[key] = self._hit_trace(route)
            trace["diagnostic_ms"] = round((time.perf_counter() - diagnostic_start) * 1000, 2)
        return result, trace

    @staticmethod
    def _hit_trace(hits: list) -> list[dict]:
        return [{"pk": str(hit["entity"]["pk"]), "id": KnowledgeBase._item(hit["entity"])["id"],
                 "score": float(hit["distance"])} for hit in hits]

    def article_sources(self, law_name: str, article_number: str, source_file: str | None = None) -> list[dict]:
        filters = ["law_key == " + json.dumps(normalize_law_name(law_name), ensure_ascii=False),
                   "number_key == " + json.dumps(_number_key(article_number), ensure_ascii=False)]
        if source_file:
            filters.append("source_file == " + json.dumps(source_file, ensure_ascii=False))
        matches = {row["source_file"]: {key: row[key] for key in ("law_name", "article_number", "source_file")}
                   for row in self._query(" and ".join(filters), ["law_name", "article_number", "source_file"])}
        return [matches[key] for key in sorted(matches)]

    def get_article(self, law_name: str, article_number: str, source_file: str | None = None) -> dict | None:
        number = normalize_article_number(article_number)
        filters = ["law_name == " + json.dumps(law_name, ensure_ascii=False),
                   "article_number == " + json.dumps(number, ensure_ascii=False)]
        if source_file:
            filters.append("source_file == " + json.dumps(source_file, ensure_ascii=False))
        parts = sorted(self._query(" and ".join(filters)), key=lambda row: (row["source_file"], row["part"]))
        if not parts:
            return None
        selected = parts[0]["source_file"]
        parts = [part for part in parts if part["source_file"] == selected]
        pages = sorted({page for part in parts for page in part["pages"]})
        result = self._item(parts[0])
        result.pop("id")  # Existing full-article contract; callers assign citation ID.
        result.update(text=parts[0].get("full_text") or "\n\n".join(part["text"] for part in parts), pages=pages)
        if pages:
            result.update(start_page=pages[0], end_page=pages[-1])
        return result

    @staticmethod
    def _item(row: dict) -> dict:
        return {
            "id": f"{row['source_file']}::{article_label(row['article_number'])}",
            "law_name": row["law_name"], "article_number": row["article_number"],
            "article_label": article_label(row["article_number"]), "text": row["text"],
            "source_file": row["source_file"], "source_type": row["source_type"], "pages": row["pages"],
        }
