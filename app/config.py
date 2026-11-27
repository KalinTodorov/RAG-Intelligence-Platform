from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CHECK_TIMEOUT_S = 2.0
S3_IO_TIMEOUT_S = 30.0
# One client serves embed and generate. Measured on the dev laptop: the FIRST
# 7B generation (cold load + grammar compile) exceeded 120 s; warm calls are
# seconds. 300 s keeps a cold first query from failing with a 503.
OLLAMA_TIMEOUT_S = 300.0
# Spec defaults; the chunker imports these so the window has one source.
DEFAULT_CHUNK_TOKENS = 600
DEFAULT_OVERLAP_TOKENS = 80


def validate_chunk_window(chunk_tokens: int, overlap_tokens: int) -> None:
    """The one window rule, shared by Settings and the pure chunker."""
    if chunk_tokens <= 0 or not 0 <= overlap_tokens < chunk_tokens:
        raise ValueError("require chunk_tokens > 0 and 0 <= overlap_tokens < chunk_tokens")


class Settings(BaseSettings):
    """Environment-only configuration (NFR-3).

    .env is a shell-style env var file (the same one docker compose reads), not
    a config format; host-side scripts pick it up, containers get real env vars.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Runtime connection: the dedicated NON-OWNER app role (RLS applies to it).
    database_url: str = "postgresql+asyncpg://rag_app:rag_app@localhost:5432/rag"
    # Owner connection for migrations and seeding; falls back to database_url.
    migration_database_url: str = ""
    app_db_password: str = "rag_app"  # noqa: S105 - local-demo default, real value from env
    jwt_public_key: str = ""
    redis_url: str = "redis://localhost:6379/0"
    s3_endpoint_url: str = "http://localhost:8333"
    s3_access_key_id: str = "local-dev"
    s3_secret_access_key: str = "local-dev"  # noqa: S105 - local-demo default, real value from env
    s3_bucket: str = "rag-documents"
    s3_region: str = "us-east-1"
    # Real 10-K HTML runs multi-MB and the largest exceed 25; 50 admits the
    # whole EDGAR scale corpus (ticket 10) while still bounding request size.
    max_upload_mb: int = 50
    chunk_tokens: int = DEFAULT_CHUNK_TOKENS
    chunk_overlap_tokens: int = DEFAULT_OVERLAP_TOKENS
    ollama_base_url: str = "http://localhost:11434"
    embed_model: str = "nomic-embed-text"
    llm_model: str = "qwen2.5:7b-instruct"
    # The faithfulness judge (ticket 13): same local 7B by default, but a
    # separate knob — judge model + rubric version ride in the run config hash.
    judge_model: str = "qwen2.5:7b-instruct"
    # "fake" swaps in the deterministic offline providers (tests, CI, eval
    # smoke, GPU-less demo); "ollama" is the real local model stack.
    provider_mode: Literal["ollama", "fake"] = "ollama"
    # Rerank slot: off by default (spec). When enabled, an in-process ONNX
    # cross-encoder (scripts/download_reranker.py fetches the pinned model).
    # The dir is a path, not a model identity: the artifacts are SHA-256 pinned
    # in the download script, so a model change is a code change (new git SHA)
    # and the eval config hash needs only the flag (eval/README.md).
    rerank_enabled: bool = False
    rerank_model_dir: str = "models/reranker"
    embed_batch_size: int = 32
    embed_concurrency: int = 4
    ingest_concurrency: int = 4
    ingest_max_attempts: int = 3
    ingest_retry_base_s: float = 1.0
    retrieval_candidates: int = 40
    rrf_k: int = 60
    log_level: str = "INFO"
    # Langfuse v3 tracing: off unless configured, so tests/CI and Langfuse-free
    # demos run unchanged. Compose enables it against the self-hosted stack.
    langfuse_enabled: bool = False
    langfuse_host: str = "http://localhost:3000"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    @model_validator(mode="after")
    def _check_chunk_window(self) -> "Settings":
        validate_chunk_window(self.chunk_tokens, self.chunk_overlap_tokens)
        return self

    @model_validator(mode="after")
    def _check_ingest_limits(self) -> "Settings":
        if min(self.embed_batch_size, self.embed_concurrency, self.ingest_concurrency) < 1:
            raise ValueError("embed_batch_size, embed_concurrency, ingest_concurrency must be >= 1")
        if self.ingest_max_attempts < 1:
            raise ValueError("ingest_max_attempts must be >= 1")
        if self.ingest_retry_base_s < 0:
            raise ValueError("ingest_retry_base_s must be >= 0")
        return self

    @model_validator(mode="after")
    def _check_retrieval_limits(self) -> "Settings":
        if min(self.retrieval_candidates, self.rrf_k) < 1:
            raise ValueError("retrieval_candidates and rrf_k must be >= 1")
        return self

    @model_validator(mode="after")
    def _check_langfuse(self) -> "Settings":
        if self.langfuse_enabled and not (self.langfuse_public_key and self.langfuse_secret_key):
            raise ValueError("langfuse_enabled requires both langfuse API keys")
        return self
