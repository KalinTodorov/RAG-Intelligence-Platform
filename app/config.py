from pydantic_settings import BaseSettings, SettingsConfigDict

CHECK_TIMEOUT_S = 2.0
S3_IO_TIMEOUT_S = 30.0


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
    log_level: str = "INFO"
