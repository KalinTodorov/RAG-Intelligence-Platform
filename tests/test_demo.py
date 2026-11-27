"""Ticket 14, seam 1: the demo walkthrough doubles as an end-to-end smoke test.

The full persona narrative runs over the ISOLATED fixture corpus on the
deterministic fake providers (free, GPU-less, Langfuse-free) — the same seam-1
bootstrap as the eval smoke. The hard expectations are provider-independent: the
member gets a cited answer; tenant B gets nothing; the outsider's ACL question
is scoped to the memo via document_ids, so the ACL filters it out before the
grant (zero-source abstention) and surfaces it after (a memo citation) — the
flip is crisp on the extractive fake exactly as on the real model. A
failure-injection test proves the smoke bites when a guarantee breaks, and that
the ACL is restored either way.
"""

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import Settings
from app.demokit import (
    DEFAULT_LANGFUSE_HOST,
    LANGFUSE_PROJECT_ID,
    DemoError,
    DemoStep,
    default_wait_job,
    render_step,
    resolve_fixture_ids,
    run_demo,
)
from app.evalkit import CorpusManifest, EvalDataset
from app.evalrun import resolve_corpus
from app.generation import Citation
from app.personas import PERSONAS
from app.worker import ingest_document
from tests.conftest import (
    RecordingTracer,
    ScriptedLLM,
    app_client,
    post_upload,
    token_for,
    worker_ctx,
)
from tests.test_eval_runner import dataset, eval_settings, fixture_manifest, manifest

ROOT = Path(__file__).resolve().parents[1]

# Re-export the imported module-scoped fixtures so pytest resolves them here
# (fixture_manifest depends on manifest). __all__ marks them used, so ruff does
# not flag F401/F811 on the test parameters that shadow these names.
__all__ = ["dataset", "eval_settings", "fixture_manifest", "manifest"]


def _cites(citations: list[Citation], memo_id: str) -> bool:
    return any(str(c.document_id) == memo_id for c in citations)


def _tokens(jwt_keypair: tuple[str, str]) -> dict[str, str]:
    return {key: token_for(key, jwt_keypair[0]) for key in PERSONAS}


def _worker_wait(engine: AsyncEngine, settings: Settings) -> Callable[[str, str], Awaitable[None]]:
    async def wait_job(job_id: str, token: str) -> None:
        await ingest_document(worker_ctx(engine, settings), job_id)

    return wait_job


@pytest.mark.demo_smoke
async def test_demo_walkthrough_smoke(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    fixture_manifest: CorpusManifest,
    dataset: EvalDataset,
) -> None:
    tracer = RecordingTracer()
    lines: list[str] = []
    tokens = _tokens(jwt_keypair)
    engine = create_async_engine(eval_settings.database_url)
    try:
        async with app_client(eval_settings, tracer=tracer) as client:
            report = await run_demo(
                client,
                tokens=tokens,
                manifest=fixture_manifest,
                dataset=dataset,
                root=ROOT,
                wait_job=_worker_wait(engine, eval_settings),
                on_line=lines.append,
            )
            ids = await resolve_fixture_ids(client, tokens["insider"], fixture_manifest)
            memo_id = ids["memo-project-falcon"]
            # The walkthrough restored the freeze: the eval runner's STRICT
            # whole-corpus resolution now passes over the same isolated DB.
            await resolve_corpus(client, tokens["insider"], fixture_manifest)
    finally:
        await engine.dispose()

    assert report.passed, report.failures
    assert report.restored
    assert report.ingested == [
        d.corpus_key for d in fixture_manifest.documents if d.fixture_path is not None
    ]
    assert [s.persona for s in report.steps] == [
        "member-a",
        "outsider",
        "user-b",
        "outsider",
        "outsider",
    ]
    member, pre_grant, cross_tenant, post_grant, post_revoke = report.steps
    # 1. member gets a cited answer (natural retrieval).
    assert not member.abstained and member.citations
    # 2. outsider abstains before the grant — the scoped memo is ACL-filtered.
    assert pre_grant.abstained and not _cites(pre_grant.citations, memo_id)
    # 3. tenant B retrieves nothing and abstains (model-independent).
    assert cross_tenant.abstained and not cross_tenant.citations
    # 4. the grant flips the answer: the very next query cites the memo (AC-4).
    assert not post_grant.abstained and _cites(post_grant.citations, memo_id)
    # 5. revoke removes access again — the outsider abstains once more.
    assert post_revoke.abstained and not _cites(post_revoke.citations, memo_id)
    # Every query step ran through the API with its own trace.
    trace_ids = {t["trace_id"] for t in tracer.traces}
    assert all(s.trace_id in trace_ids for s in report.steps)
    # The transcript is readable and carries the trace links + the AC-4 story.
    text = "\n".join(lines)
    assert "ABSTAINED" in text  # tenant B (and the real model's outsider) abstain
    assert f"/project/{LANGFUSE_PROJECT_ID}/traces/" in text
    assert "AC-4" in text
    assert "-> OK" in text and "-> FAIL" not in text


@pytest.mark.demo_smoke
async def test_demo_smoke_bites_on_broken_guarantee(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    fixture_manifest: CorpusManifest,
    dataset: EvalDataset,
) -> None:
    """An LLM that always abstains breaks the member's cited answer and the
    post-grant flip: the report fails loudly, and the ACL is still restored."""
    empty = json.dumps({"answer": "The sources do not cover this question.", "claims": []})
    # Two generation calls: the member query and the post-grant outsider query.
    # The pre-grant / post-revoke outsider queries are scoped to the ACL-blocked
    # memo (no sources) and tenant B has nothing, so neither ever generates.
    llm = ScriptedLLM([empty] * 2)
    tokens = _tokens(jwt_keypair)
    engine = create_async_engine(eval_settings.database_url)
    try:
        async with app_client(eval_settings, llm=llm) as client:
            report = await run_demo(
                client,
                tokens=tokens,
                manifest=fixture_manifest,
                dataset=dataset,
                root=ROOT,
                wait_job=_worker_wait(engine, eval_settings),
            )
            await resolve_corpus(client, tokens["insider"], fixture_manifest)
    finally:
        await engine.dispose()
    assert not report.passed
    assert any("member-a" in f for f in report.failures)
    assert any("AC-4" in f for f in report.failures)
    assert report.restored  # the finally-revoke ran despite the failed flip


def test_render_step_abstained_with_trace_link() -> None:
    step = DemoStep(
        persona="outsider",
        label="Restricted-file outsider",
        question="What price per share?",
        expect="outsider never cites the restricted memo",
        abstained=True,
        answer="No authorized documents are available to answer this question.",
        citations=[],
        trace_id="abc123",
        ok=True,
    )
    text = render_step(step, DEFAULT_LANGFUSE_HOST)
    assert "Restricted-file outsider (outsider) asks:" in text
    assert "Q: What price per share?" in text
    assert "ABSTAINED" in text
    assert "guarantee: outsider never cites the restricted memo -> OK" in text
    assert f"{DEFAULT_LANGFUSE_HOST}/project/{LANGFUSE_PROJECT_ID}/traces/abc123" in text


def test_render_step_answered_with_citation_and_fail() -> None:
    citation = Citation(
        chunk_id=uuid4(),
        document_id=uuid4(),
        title="AAPL 10-K 2024-11-01",
        page_start=3,
        page_end=4,
        quote="The Company's reportable segments consist of the Americas.",
    )
    step = DemoStep(
        persona="member-a",
        label="Tenant A member",
        question="What are Apple's reportable segments?",
        expect="member receives a cited answer",
        abstained=False,
        answer="Americas, Europe, Greater China, Japan and Rest of Asia Pacific.",
        citations=[citation],
        trace_id="def456",
        ok=False,
    )
    text = render_step(step, DEFAULT_LANGFUSE_HOST)
    assert "ANSWERED (1 citation(s))" in text
    assert 'cite: AAPL 10-K 2024-11-01 — "The Company' in text
    assert "guarantee: member receives a cited answer -> FAIL" in text


async def test_default_wait_job_raises_on_failed_job(
    client: httpx.AsyncClient, upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    upload = await post_upload(client, token, content=b"not a real pdf", filename="bad.pdf")
    assert upload.status_code == 202
    job_id = upload.json()["job_id"]
    engine = create_async_engine(upload_settings.database_url)
    try:
        await ingest_document(worker_ctx(engine, upload_settings), job_id)
    finally:
        await engine.dispose()
    with pytest.raises(DemoError, match="ingest failed"):
        await default_wait_job(client, job_id, token)


async def test_default_wait_job_times_out_on_pending_job(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    upload = await post_upload(client, token)
    assert upload.status_code == 202
    job_id = upload.json()["job_id"]
    with pytest.raises(DemoError, match="did not finish"):
        await default_wait_job(client, job_id, token, timeout_s=0.3)
