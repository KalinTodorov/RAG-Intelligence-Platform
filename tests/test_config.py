"""Chunk window is configuration-driven (env-only, NFR-3), not hardcoded."""

import pytest
from pydantic import ValidationError

from app.chunker import DEFAULT_CHUNK_TOKENS, DEFAULT_OVERLAP_TOKENS
from app.config import Settings


def test_chunk_settings_defaults_match_spec() -> None:
    settings = Settings()
    assert settings.chunk_tokens == DEFAULT_CHUNK_TOKENS == 600
    assert settings.chunk_overlap_tokens == DEFAULT_OVERLAP_TOKENS == 80


def test_chunk_settings_come_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHUNK_TOKENS", "300")
    monkeypatch.setenv("CHUNK_OVERLAP_TOKENS", "40")
    settings = Settings()
    assert settings.chunk_tokens == 300
    assert settings.chunk_overlap_tokens == 40


def test_invalid_chunk_settings_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(chunk_tokens=100, chunk_overlap_tokens=100)
    with pytest.raises(ValidationError):
        Settings(chunk_tokens=0)
    with pytest.raises(ValidationError):
        Settings(chunk_overlap_tokens=-1)


def test_upload_cap_default_admits_real_10ks() -> None:
    # _env_file=None: the committed default, not a developer's local .env.
    assert Settings(_env_file=None).max_upload_mb == 50


def test_embedder_settings_defaults() -> None:
    settings = Settings()
    assert settings.ollama_base_url == "http://localhost:11434"
    assert settings.embed_model == "nomic-embed-text"
    assert settings.embed_batch_size == 32
    assert settings.embed_concurrency == 4


def test_ingest_settings_defaults() -> None:
    settings = Settings()
    assert settings.ingest_concurrency == 4
    assert settings.ingest_max_attempts == 3
    assert settings.ingest_retry_base_s == 1.0


def test_ingest_settings_come_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434")
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    monkeypatch.setenv("EMBED_BATCH_SIZE", "16")
    monkeypatch.setenv("EMBED_CONCURRENCY", "2")
    monkeypatch.setenv("INGEST_CONCURRENCY", "8")
    monkeypatch.setenv("INGEST_MAX_ATTEMPTS", "5")
    monkeypatch.setenv("INGEST_RETRY_BASE_S", "0.25")
    settings = Settings()
    assert settings.ollama_base_url == "http://ollama:11434"
    assert settings.embed_batch_size == 16
    assert settings.embed_concurrency == 2
    assert settings.ingest_concurrency == 8
    assert settings.ingest_max_attempts == 5
    assert settings.ingest_retry_base_s == 0.25


@pytest.mark.parametrize(
    "overrides",
    [
        {"embed_batch_size": 0},
        {"embed_concurrency": 0},
        {"ingest_concurrency": 0},
        {"ingest_max_attempts": 0},
        {"ingest_retry_base_s": -1.0},
    ],
)
def test_invalid_ingest_settings_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(**overrides)


def test_retrieval_settings_defaults_match_spec() -> None:
    settings = Settings()
    assert settings.retrieval_candidates == 40
    assert settings.rrf_k == 60


def test_retrieval_settings_come_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETRIEVAL_CANDIDATES", "25")
    monkeypatch.setenv("RRF_K", "30")
    settings = Settings()
    assert settings.retrieval_candidates == 25
    assert settings.rrf_k == 30


@pytest.mark.parametrize(
    "overrides",
    [{"retrieval_candidates": 0}, {"rrf_k": 0}, {"retrieval_candidates": -1}, {"rrf_k": -1}],
)
def test_invalid_retrieval_settings_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(**overrides)
