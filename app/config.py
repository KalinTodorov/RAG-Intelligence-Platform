from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CHECK_TIMEOUT_S = 2.0
S3_IO_TIMEOUT_S = 30.0
# A cold model load on the laptop GPU can take tens of seconds.
EMBED_TIMEOUT_S = 120.0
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
    max_upload_mb: int = 25
    chunk_tokens: int = DEFAULT_CHUNK_TOKENS
    chunk_overlap_tokens: int = DEFAULT_OVERLAP_TOKENS
    ollama_base_url: str = "http://localhost:11434"
    embed_model: str = "nomic-embed-text"
    embed_batch_size: int = 32
    embed_concurrency: int = 4
    ingest_concurrency: int = 4
    ingest_max_attempts: int = 3
    ingest_retry_base_s: float = 1.0
    retrieval_candidates: int = 40
    rrf_k: int = 60
    log_level: str = "INFO"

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
