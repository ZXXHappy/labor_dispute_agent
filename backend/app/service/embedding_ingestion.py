"""入库专用限流、有限重试与可校验的原子向量缓存；复用原有 Embedding。"""

import hashlib
import json
import os
from pathlib import Path
import tempfile
from zipfile import BadZipFile

from aiolimiter import AsyncLimiter
import numpy as np
from requests.exceptions import RequestException
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from .legal_corpus import digest
from .knowledge import BailianEmbeddings


def atomic_json(path: Path, value):
    """先落盘再替换；硬中断最多留下临时文件，不能破坏已提交文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
        f.write(
            (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        )
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


class EmbeddingCache:
    """每个精确文本一个缓存，记录身份、向量校验和；损坏时删除后重新计算。"""

    def __init__(self, root, model, dimension):
        self.root, self.model, self.dimension = Path(root), model, dimension
        self.root.mkdir(parents=True, exist_ok=True)
        self.corruptions = 0

    def key(self, text, kind="document"):
        return digest(
            json.dumps(
                [self.model, self.dimension, kind, text],
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )

    def path(self, text, kind="document"):
        return self.root / (self.key(text, kind) + ".npz")

    def get(self, text, kind="document"):
        path = self.path(text, kind)
        if not path.exists():
            return None
        try:
            with np.load(path, allow_pickle=False) as stored:
                vector = stored["vector"]
                if (
                    vector.shape != (self.dimension,)
                    or not np.isfinite(vector).all()
                    or str(stored["key"]) != self.key(text, kind)
                    or str(stored["checksum"])
                    != hashlib.sha256(vector.tobytes()).hexdigest()
                ):
                    raise ValueError("损坏的向量缓存")
                return vector.tolist()
        except (OSError, ValueError, KeyError, EOFError, BadZipFile):
            self.corruptions += 1
            path.unlink(missing_ok=True)
            return None

    def put(self, text, vector, kind="document"):
        array = np.asarray(vector, dtype=np.float32)
        if array.shape != (self.dimension,) or not np.isfinite(array).all():
            raise ValueError("缓存向量维度或数值无效")
        with tempfile.NamedTemporaryFile(
            dir=self.root, suffix=".tmp", delete=False
        ) as f:
            temp = Path(f.name)
            np.savez(
                f,
                vector=array,
                key=self.key(text, kind),
                checksum=hashlib.sha256(array.tobytes()).hexdigest(),
            )
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.path(text, kind))


def retryable(exc):
    status = getattr(exc, "status_code", None)
    return (
        status == 429
        or status in {408, 500, 502, 503, 504}
        or isinstance(exc, (RequestException, TimeoutError))
        or type(exc).__name__ in {"APITimeoutError", "GatewayTimeoutError"}
    )


class IngestionEmbedding:
    def __init__(self, settings, cache, workers, receipt_path):
        if settings.embedding_rpm <= 0 or settings.embedding_tpm < 7500:
            raise ValueError("RPM 必须为正，TPM 至少容纳一批保守预留量 7500")
        self.settings, self.cache, self.workers = settings, cache, workers
        # 匀速请求而不是一分钟起始突发；TPM 按 UTF-8 字节保守预留，重试重新计入。
        self.rpm = AsyncLimiter(1, 60 / settings.embedding_rpm)
        self.tpm = AsyncLimiter(settings.embedding_tpm, 60)
        self.receipt_path = Path(receipt_path)
        self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
        self.retries = 0

    async def embed(self, texts, kind="document"):
        missing = list(
            dict.fromkeys(t for t in texts if self.cache.get(t, kind) is None)
        )
        if missing:
            embedding = BailianEmbeddings(
                self.settings.embedding_model,
                self.settings.api_key,
                self.settings.embedding_timeout,
            )
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(4),
                wait=wait_exponential_jitter(multiplier=2, max=20),
                retry=retry_if_exception(retryable),
                reraise=True,
            ):
                with attempt:
                    if attempt.retry_state.attempt_number > 1:
                        self.retries += 1
                    await self.rpm.acquire()
                    await self.tpm.acquire(sum(len(t.encode("utf-8")) for t in missing))
                    operation = (
                        embedding.embed_documents
                        if kind == "document"
                        else lambda t: [embedding.embed_query(t[0])]
                    )
                    vectors = await self.workers.run(operation, missing)
            receipt = {
                "model": self.settings.embedding_model,
                "dimension": self.settings.embedding_dimension,
                "kind": kind,
                "text_hashes": [digest(t) for t in missing],
                "requests": list(embedding.client._usage),
            }
            # 回执先写；缓存中断后仍保留已发生请求的账务记录。
            with self.receipt_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(receipt, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            for text, vector in zip(missing, vectors):
                self.cache.put(text, vector, kind)
        result = [self.cache.get(text, kind) for text in texts]
        if any(v is None for v in result):
            raise ValueError("缓存写入后完整性校验失败")
        return result
