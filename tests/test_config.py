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
