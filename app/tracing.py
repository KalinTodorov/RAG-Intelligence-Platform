"""Langfuse v3 tracing (FR-17/FR-18): one trace per query, one per ingest attempt.

The plain Tracer is a no-op and the default everywhere Langfuse is not
configured (tests, CI, Langfuse-free demos), so the app never depends on
Langfuse being up. LangfuseTracer exports through the SDK's background
threads: span creation is in-memory, export failures are logged by the SDK
and never raised into the request path.

trace_id is a 32-char lowercase hex id (uuid4().hex) — the SDK's required
format. For queries it IS the request_id, so the trace_id in the API response
links straight to the Langfuse trace.

Span payloads carry ids, counts, and model names — never document text or raw
prompts (AC-9). The trace itself carries the question and the final answer;
Langfuse is the access-controlled observability store, not a log sink.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from langfuse import Langfuse, LangfuseSpan

from app.config import Settings

# Export calls run in SDK background threads; a short timeout keeps a dead
# Langfuse from holding shutdown or piling up retries.
LANGFUSE_TIMEOUT_S = 5


class Span:
    """No-op span handle. Update payloads must stay id/count/metadata-only."""

    def update(self, *, output: Any = None, metadata: Any = None) -> None:
        pass

    def update_trace(
        self,
        *,
        user_id: str | None = None,
        tags: list[str] | None = None,
        metadata: Any = None,
        output: Any = None,
    ) -> None:
        pass


class Tracer:
    """No-op tracer — the default when Langfuse is disabled."""

    @contextmanager
    def trace(
        self,
        *,
        trace_id: str,
        name: str,
        input: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[Span]:
        yield Span()

    @contextmanager
    def span(self, name: str, *, metadata: dict[str, Any] | None = None) -> Iterator[Span]:
        yield Span()

    def flush(self) -> None:
        pass

    async def aclose(self) -> None:
        pass


class _LiveSpan(Span):
    """Adapts the SDK span to the facade (and keeps return types None)."""

    def __init__(self, span: LangfuseSpan) -> None:
        self._span = span

    def update(self, *, output: Any = None, metadata: Any = None) -> None:
        self._span.update(output=output, metadata=metadata)

    def update_trace(
        self,
        *,
        user_id: str | None = None,
        tags: list[str] | None = None,
        metadata: Any = None,
        output: Any = None,
    ) -> None:
        self._span.update_trace(user_id=user_id, tags=tags, metadata=metadata, output=output)


class LangfuseTracer(Tracer):
    """Exports to self-hosted Langfuse v3. Nesting is automatic: the SDK
    propagates the current span through contextvars, so spans opened inside
    a trace (or another span) attach to it, including in TaskGroup children."""

    def __init__(self, settings: Settings) -> None:
        self._client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
            timeout=LANGFUSE_TIMEOUT_S,
        )

    @contextmanager
    def trace(
        self,
        *,
        trace_id: str,
        name: str,
        input: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[Span]:
        with self._client.start_as_current_span(
            name=name,
            trace_context={"trace_id": trace_id},
            input=input,
            metadata=metadata,
        ) as span:
            yield _LiveSpan(span)

    @contextmanager
    def span(self, name: str, *, metadata: dict[str, Any] | None = None) -> Iterator[Span]:
        with self._client.start_as_current_span(name=name, metadata=metadata) as span:
            yield _LiveSpan(span)

    def flush(self) -> None:
        self._client.flush()

    async def aclose(self) -> None:
        # shutdown() flushes and joins the export threads; keep it off the loop.
        await asyncio.to_thread(self._client.shutdown)
