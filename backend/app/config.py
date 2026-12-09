from dataclasses import dataclass, field
import os
import sys
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False, default_factory=lambda: os.getenv("DASHSCOPE_API_KEY", ""))
    base_url: str = field(default_factory=lambda: os.getenv("BAILIAN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
    chat_model: str = field(default_factory=lambda: os.getenv("CHAT_MODEL", "qwen-flash"))
    chat_timeout: float = field(default_factory=lambda: float(os.getenv("CHAT_TIMEOUT", "60")))
    embedding_model: str = field(default_factory=lambda: os.getenv("EMBEDDING_MODEL", "text-embedding-v3"))
    embedding_timeout: float = field(default_factory=lambda: float(os.getenv("EMBEDDING_TIMEOUT", "30")))
    worker_rights_mcp_command: str = field(default_factory=lambda: os.getenv("WORKER_RIGHTS_MCP_COMMAND", sys.executable))
    worker_rights_mcp_timeout: float = field(default_factory=lambda: float(os.getenv("WORKER_RIGHTS_MCP_TIMEOUT", "30")))
    
    
    milvus_uri: str = field(default_factory=lambda: os.getenv("MILVUS_URI", "http://127.0.0.1:19530"))
    milvus_token: str = field(default_factory=lambda: os.getenv("MILVUS_TOKEN", ""))
    milvus_collection: str = field(default_factory=lambda: os.getenv("MILVUS_COLLECTION", "labor_law_v4_1024"))
    milvus_timeout: float = field(default_factory=lambda: float(os.getenv("MILVUS_TIMEOUT", "30")))
    embedding_dimension: int = field(default_factory=lambda: int(os.getenv("EMBEDDING_DIMENSION", "1024")))
    retrieval_strategy: str = field(default_factory=lambda: os.getenv("RETRIEVAL_STRATEGY", "hybrid_rerank"))
    dense_candidates: int = field(default_factory=lambda: int(os.getenv("DENSE_CANDIDATES", "20")))
    sparse_candidates: int = field(default_factory=lambda: int(os.getenv("SPARSE_CANDIDATES", "20")))
    fusion_candidates: int = field(default_factory=lambda: int(os.getenv("FUSION_CANDIDATES", "40")))
    rrf_k: int = field(default_factory=lambda: int(os.getenv("RRF_K", "60")))
    rerank_model: str = field(default_factory=lambda: os.getenv("RERANK_MODEL", "qwen3-rerank"))
    rerank_url: str = field(default_factory=lambda: os.getenv("RERANK_URL", ""))
    rerank_timeout: float = field(default_factory=lambda: float(os.getenv("RERANK_TIMEOUT", "10")))
    blocking_io_workers: int = field(default_factory=lambda: int(os.getenv("BLOCKING_IO_WORKERS", "8")))
    agent_concurrency: int = field(default_factory=lambda: int(os.getenv("AGENT_CONCURRENCY", "4")))
    agent_max_cycles: int = field(default_factory=lambda: int(os.getenv("AGENT_MAX_CYCLES", "64")))
    agent_max_tool_calls: int = field(default_factory=lambda: int(os.getenv("AGENT_MAX_TOOL_CALLS", "24")))
    agent_tool_attempts: int = field(default_factory=lambda: int(os.getenv("AGENT_TOOL_ATTEMPTS", "2")))
    checkpoint_db_path: Path = field(default_factory=lambda: Path(os.getenv("CHECKPOINT_DB_PATH", "./data/cases.sqlite3")))
    attachment_dir: Path = field(default_factory=lambda: Path(os.getenv("CASE_ATTACHMENT_DIR", "./data/attachments")))
    business_mysql_database: str = field(default_factory=lambda: os.getenv("BUSINESS_MYSQL_DATABASE", "labor_business"))
    business_mysql_user: str = field(default_factory=lambda: os.getenv("BUSINESS_MYSQL_USER", ""))
    business_mysql_password: str = field(repr=False, default_factory=lambda: os.getenv("BUSINESS_MYSQL_PASSWORD", ""))
    business_mysql_pool_size: int = field(default_factory=lambda: int(os.getenv("BUSINESS_MYSQL_POOL_SIZE", "4")))
    legal_mysql_host: str = field(default_factory=lambda: os.getenv("LEGAL_MYSQL_HOST", "127.0.0.1"))
    legal_mysql_port: int = field(default_factory=lambda: int(os.getenv("LEGAL_MYSQL_PORT", "13306")))
    legal_mysql_database: str = field(default_factory=lambda: os.getenv("LEGAL_MYSQL_DATABASE", "legal_knowledge"))
    legal_mysql_user: str = field(default_factory=lambda: os.getenv("LEGAL_MYSQL_USER", ""))
    legal_mysql_password: str = field(repr=False, default_factory=lambda: os.getenv("LEGAL_MYSQL_PASSWORD", ""))
    legal_mysql_pool_size: int = field(default_factory=lambda: int(os.getenv("LEGAL_MYSQL_POOL_SIZE", "4")))
    embedding_rpm: int = field(default_factory=lambda: int(os.getenv("EMBEDDING_RPM", "600")))
    embedding_tpm: int = field(default_factory=lambda: int(os.getenv("EMBEDDING_TPM", "1200000")))

    def validate(self) -> None:
        if not self.worker_rights_mcp_command.strip() or not 0 < self.worker_rights_mcp_timeout <= 120:
            raise ValueError("WORKER_RIGHTS_MCP_COMMAND 不能为空，WORKER_RIGHTS_MCP_TIMEOUT 必须大于0且不超过120秒")
        if not 1 <= self.agent_concurrency <= 16 or not 1 <= self.agent_tool_attempts <= 3:
            raise ValueError("Agent 并发或工具重试配置无效")
        if not 8 <= self.agent_max_cycles <= 128 or not 1 <= self.agent_max_tool_calls <= 48:
            raise ValueError("Agent 执行预算无效")
        if not self.api_key:
            raise ValueError("必须设置 DASHSCOPE_API_KEY")
        if not 1 <= self.blocking_io_workers <= 64:
            raise ValueError("BLOCKING_IO_WORKERS 必须在1到64之间")
        if not 0 < self.chat_timeout <= 120 or not 0 < self.embedding_timeout <= 120:
            raise ValueError("CHAT_TIMEOUT 和 EMBEDDING_TIMEOUT 必须大于0且不超过120秒")
        
        if self.retrieval_strategy not in {"dense", "hybrid", "hybrid_rerank"}:
            raise ValueError("RETRIEVAL_STRATEGY 必须为 dense、hybrid 或 hybrid_rerank")
        if not self.milvus_uri.startswith(("http://", "https://")):
            raise ValueError("MILVUS_URI 必须指向 Milvus Server，不能使用 Lite 文件")
        if not 2 <= self.embedding_dimension <= 32768 or not 0 < self.rrf_k < 16384:
            raise ValueError("嵌入维度或 RRF_K 无效")
        if any(not 1 <= count <= 500 for count in (self.dense_candidates, self.sparse_candidates, self.fusion_candidates)):
            raise ValueError("检索候选数必须在1到500之间")
        if not 0 < self.milvus_timeout <= 120 or not 0 < self.rerank_timeout <= 120:
            raise ValueError("检索与排序超时必须大于0且不超过120秒")
