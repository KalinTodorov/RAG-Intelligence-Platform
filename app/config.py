from pydantic_settings import BaseSettings, SettingsConfigDict

CHECK_TIMEOUT_S = 2.0


class Settings(BaseSettings):
    """Environment-only configuration (NFR-3). No config files are read."""

    model_config = SettingsConfigDict(extra="ignore")

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/rag"
    redis_url: str = "redis://localhost:6379/0"
    s3_endpoint_url: str = "http://localhost:8333"
    s3_access_key_id: str = "local-dev"
    s3_secret_access_key: str = "local-dev"  # noqa: S105 - local-demo default, real value from env
    s3_bucket: str = "rag-documents"
    s3_region: str = "us-east-1"
    log_level: str = "INFO"
