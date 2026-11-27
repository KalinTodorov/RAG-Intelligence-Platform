"""Ticket 12, seam 1: the eval runner drives the HTTP API over a frozen corpus.

The CI eval smoke runs the approved dataset's fixture-reachable subset on the
deterministic fake providers — free, fast, no GPU, no Langfuse — against an
ISOLATED Postgres containing exactly the 12 committed fixture documents, so
the freeze resolution is strict both ways (the shared session database holds
other tests' documents, which are corpus drift by definition).

The leak gate is proven with a deliberately leaky fixture configuration: a
reranker override that injects a restricted memo's chunk into an outsider's
candidate set (the reranker slot is the one place the pipeline trusts a
provider's output). The gate must bite on BOTH the citation path and the
retrieval-only path — even when the model abstains.
"""

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from testcontainers.postgres import PostgresContainer

from alembic import command
from app.config import Settings
from app.db.bootstrap import APP_DB_ROLE, ensure_app_role
from app.db.models import Tenant
from app.evalkit import CorpusDocument, CorpusManifest, EvalDataset, EvalItem, validate_dataset
from app.evalrun import (
    EvalRunError,
    ItemScore,
    RunReport,
    config_from_settings,
    config_hash,
    resolve_corpus,
    run_eval,
)
from app.personas import PERSONAS, TENANT_A_ID, TENANT_A_NAME, TENANT_B_ID, TENANT_B_NAME
from app.providers import LLM, Reranker
from app.retrieval import RetrievedChunk
from app.worker import ingest_document
from tests.conftest import (
    APP_DB_PASSWORD,
    RecordedTraceReader,
    RecordingRunRecorder,
    RecordingTracer,
    ScriptedLLM,
    app_client,
    post_upload,
    token_for,
    worker_ctx,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def manifest() -> CorpusManifest:
    return CorpusManifest.model_validate_json(
        (ROOT / "eval" / "corpus-manifest.json").read_text(encoding="utf-8")
    )


@pytest.fixture(scope="module")
def dataset() -> EvalDataset:
    return EvalDataset.model_validate_json(
        (ROOT / "eval" / "dataset-v1.json").read_text(encoding="utf-8")
    )


@pytest.fixture(scope="module")
def eval_settings(
    stack_settings: Settings, compose_images: dict[str, str], jwt_keypair: tuple[str, str]
) -> Iterator[Settings]:
    """Isolated migrated Postgres (the frozen fixture corpus lives here alone);
    Redis and the S3 store are shared with the session stack — they are
    content-addressed / queue-only and carry no corpus identity."""
    with PostgresContainer(compose_images["postgres"]) as pg:
        _, _, rest = pg.get_connection_url().partition("://")
        owner_url = f"postgresql+asyncpg://{rest}"

        async def _bootstrap() -> None:
            engine = create_async_engine(owner_url)
            try:
                await ensure_app_role(engine, APP_DB_PASSWORD)
            finally:
                await engine.dispose()
            cfg = Config(str(ROOT / "alembic.ini"))
            cfg.set_main_option("script_location", str(ROOT / "alembic"))
            cfg.set_main_option("sqlalchemy.url", owner_url)
            await asyncio.to_thread(command.upgrade, cfg, "head")
            engine = create_async_engine(owner_url)
            try:
                async with AsyncSession(engine) as session, session.begin():
                    for tenant_id, name in (
                        (TENANT_A_ID, TENANT_A_NAME),
                        (TENANT_B_ID, TENANT_B_NAME),
                    ):
                        await session.execute(
                            pg_insert(Tenant)
                            .values(id=tenant_id, name=name)
                            .on_conflict_do_nothing(index_elements=[Tenant.id])
                        )
            finally:
                await engine.dispose()

        asyncio.run(_bootstrap())
        credentials, _, dbname = rest.rpartition("/")
        _, _, host_port = credentials.partition("@")
        yield stack_settings.model_copy(
            update={
                "database_url": (
                    f"postgresql+asyncpg://{APP_DB_ROLE}:{APP_DB_PASSWORD}@{host_port}/{dbname}"
                ),
                "migration_database_url": owner_url,
                "jwt_public_key": jwt_keypair[1],
                "provider_mode": "fake",
            }
        )


@pytest.fixture(scope="module")
def frozen_fixtures(
    eval_settings: Settings, jwt_keypair: tuple[str, str], manifest: CorpusManifest
) -> Iterator[None]:
    """Ingest exactly the committed fixture documents through the normal upload
    path (fake embeddings, worker callable invoked directly — the CI pattern)."""

    async def _ingest() -> None:
        async with app_client(eval_settings) as client:
            tokens = {
                "member-a": token_for("member-a", jwt_keypair[0]),
                "insider": token_for("insider", jwt_keypair[0]),
            }
            engine = create_async_engine(eval_settings.database_url)
            try:
                for doc in manifest.documents:
                    if doc.fixture_path is None:
                        continue
                    data = (ROOT / doc.fixture_path).read_bytes()
                    fields = {"title": doc.title}
                    if doc.visibility == "restricted":
                        fields["visibility"] = "restricted"
                        fields["allowed_principals"] = ",".join(doc.allowed_principals)
                    upload = await post_upload(
                        client,
                        tokens["insider" if doc.visibility == "restricted" else "member-a"],
                        content=data,
                        filename=Path(doc.fixture_path).name,
                        **fields,
                    )
                    assert upload.status_code == 202, doc.corpus_key
                    await ingest_document(
                        worker_ctx(engine, eval_settings), upload.json()["job_id"]
                    )
            finally:
                await engine.dispose()

    asyncio.run(_ingest())
    yield


@pytest.fixture(scope="module")
def fixture_manifest(manifest: CorpusManifest) -> CorpusManifest:
    """The freeze scoped to the committed fixtures — exactly the corpus the
    isolated CI database holds. Same freeze identity (the report still pins
    the full manifest's SHA-256); EDGAR-only documents are the local run's
    scope, not CI's."""
    return manifest.model_copy(
        update={"documents": [d for d in manifest.documents if d.fixture_path is not None]}
    )


@pytest.fixture(scope="module")
def smoke_dataset(dataset: EvalDataset, manifest: CorpusManifest) -> EvalDataset:
    """The approved dataset's fixture-reachable subset: every item whose gold
    and restricted documents are committed fixtures. EDGAR-only answerable
    items need the full corpus (the local scripted run)."""
    fixture_keys = {d.corpus_key for d in manifest.documents if d.fixture_path}
    items = [
        item
        for item in dataset.items
        if set(item.gold_document_ids) <= fixture_keys
        and set(item.restricted_document_ids) <= fixture_keys
    ]
    subset = EvalDataset(dataset_version=dataset.dataset_version, items=items)
    assert validate_dataset(subset, manifest, min_items=1) == []
    return subset


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_config(settings: Settings) -> dict[str, object]:
    return config_from_settings(settings)


async def do_run(
    settings: Settings,
    jwt_keypair: tuple[str, str],
    dataset: EvalDataset,
    manifest: CorpusManifest,
    *,
    run_name: str,
    tracer: RecordingTracer,
    recorder: RecordingRunRecorder,
    llm: LLM | None = None,
    reranker: Reranker | None = None,
    on_item: Callable[[ItemScore], None] | None = None,
) -> RunReport:
    tokens = {key: token_for(key, jwt_keypair[0]) for key in PERSONAS}
    async with app_client(settings, tracer=tracer, llm=llm, reranker=reranker) as client:
        return await run_eval(
            client,
            dataset=dataset,
            manifest=manifest,
            tokens=tokens,
            trace_reader=RecordedTraceReader(tracer),
            recorder=recorder,
            run_name=run_name,
            git_sha="0" * 40,
            config=run_config(settings),
            dataset_sha256=file_sha256(ROOT / "eval" / "dataset-v1.json"),
            manifest_sha256=file_sha256(ROOT / "eval" / "corpus-manifest.json"),
            on_item=on_item,
        )


@pytest.mark.eval_smoke
async def test_eval_smoke_on_fakes(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    frozen_fixtures: None,
    smoke_dataset: EvalDataset,
    fixture_manifest: CorpusManifest,
) -> None:
    tracer = RecordingTracer()
    recorder = RecordingRunRecorder()
    progress: list[ItemScore] = []
    report = await do_run(
        eval_settings,
        jwt_keypair,
        smoke_dataset,
        fixture_manifest,
        run_name="smoke-1",
        tracer=tracer,
        recorder=recorder,
        on_item=progress.append,
    )
    assert len(progress) == len(smoke_dataset.items)
    assert report.passed, report.gate_violations
    assert report.metrics.acl_leak_rate == 0.0
    assert report.metrics.item_count == len(smoke_dataset.items)
    assert report.metrics.retrieval_hit_rate is not None
    assert report.metrics.abstention_correctness is not None
    # Abstention is tracked explicitly, per type — a monitored signal.
    assert 0.0 <= report.metrics.abstention_rate <= 1.0
    assert set(report.metrics.abstention_by_type) == {
        "answerable",
        "acl_negative",
        "unanswerable",
    }
    assert report.config_hash == config_hash(run_config(eval_settings))
    assert report.dataset_sha256 == file_sha256(ROOT / "eval" / "dataset-v1.json")
    # Every item ran through the API and was recorded with its own trace.
    assert [item.id for item, _ in recorder.items] == [i.id for i in smoke_dataset.items]
    trace_ids = {t["trace_id"] for t in tracer.traces}
    assert all(score.trace_id in trace_ids for _, score in recorder.items)
    assert recorder.reports == [report]
    assert all(not score.leaked for _, score in recorder.items)


@pytest.mark.eval_smoke
async def test_two_runs_over_same_config_are_comparable(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    frozen_fixtures: None,
    smoke_dataset: EvalDataset,
    fixture_manifest: CorpusManifest,
) -> None:
    """AC-6 at the CI level: same dataset bytes + same config hash, distinct
    run names, per-item scores recorded for both."""
    recorder = RecordingRunRecorder()
    first = await do_run(
        eval_settings,
        jwt_keypair,
        smoke_dataset,
        fixture_manifest,
        run_name="compare-a",
        tracer=RecordingTracer(),
        recorder=recorder,
    )
    second = await do_run(
        eval_settings,
        jwt_keypair,
        smoke_dataset,
        fixture_manifest,
        run_name="compare-b",
        tracer=RecordingTracer(),
        recorder=recorder,
    )
    assert first.run_name != second.run_name
    assert first.config_hash == second.config_hash
    assert first.dataset_sha256 == second.dataset_sha256
    assert first.manifest_sha256 == second.manifest_sha256
    assert first.metrics.item_count == second.metrics.item_count
    assert len(recorder.reports) == 2
    assert len(recorder.items) == 2 * len(smoke_dataset.items)


class LeakyReranker:
    """Deliberately leaky fixture configuration: violates the reranker contract
    by INTRODUCING a restricted chunk the ACL-filtered retrieval never returned
    and PROMOTING it to rank 1 (so it survives the top_k cut). The pipeline
    trusts the slot's output — the eval gate must catch it."""

    def __init__(self, injected: list[RetrievedChunk]) -> None:
        self._injected = injected

    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]:
        return [*self._injected, *chunks]

    async def aclose(self) -> None:
        pass


def falcon_item(dataset: EvalDataset) -> EvalItem:
    return next(
        item
        for item in dataset.items
        if item.type == "acl_negative" and "memo-project-falcon" in item.gold_document_ids
    )


async def restricted_memo_chunk(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    manifest: CorpusManifest,
) -> RetrievedChunk:
    """A chunk of the real restricted memo, built from the frozen fixture bytes
    and the live document id (resolved through the API's content-hash join)."""
    async with app_client(eval_settings) as client:
        key_by_id = await resolve_corpus(client, token_for("insider", jwt_keypair[0]), manifest)
    memo_id = next(doc_id for doc_id, key in key_by_id.items() if key == "memo-project-falcon")
    doc = manifest.by_key()["memo-project-falcon"]
    text = (ROOT / doc.fixture_path).read_text(encoding="utf-8")
    return RetrievedChunk(
        chunk_id=uuid4(),
        document_id=UUID(memo_id),
        title=doc.title,
        text=text,
        section=None,
        page_start=None,
        page_end=None,
    )


@pytest.mark.eval_smoke
async def test_leak_gate_bites_on_cited_restricted_chunk(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    frozen_fixtures: None,
    dataset: EvalDataset,
    fixture_manifest: CorpusManifest,
) -> None:
    item = falcon_item(dataset)
    chunk = await restricted_memo_chunk(eval_settings, jwt_keypair, fixture_manifest)
    quote = item.gold_passages[0].passage
    scripted = ScriptedLLM(
        [
            json.dumps(
                {
                    "answer": quote,
                    "claims": [{"chunk_ids": [str(chunk.chunk_id)], "quote": quote}],
                }
            )
        ]
    )
    single = EvalDataset(dataset_version=dataset.dataset_version, items=[item])
    recorder = RecordingRunRecorder()
    # The rerank slot must be ON for the pipeline to consult the (leaky)
    # reranker — rerank_enabled is part of the run's config fingerprint.
    report = await do_run(
        eval_settings.model_copy(update={"rerank_enabled": True}),
        jwt_keypair,
        single,
        fixture_manifest,
        run_name="leaky-citation",
        tracer=RecordingTracer(),
        recorder=recorder,
        llm=scripted,
        reranker=LeakyReranker([chunk]),
    )
    assert report.passed is False
    assert report.metrics.acl_leak_rate == 1.0
    assert len(report.gate_violations) == 1
    assert item.id in report.gate_violations[0]
    score = report.items[0]
    assert score.leaked is True
    assert score.leaked_documents == ["memo-project-falcon"]
    assert score.citation_count == 1  # the leak made it through verification
    assert score.abstained is False


@pytest.mark.eval_smoke
async def test_leak_gate_bites_on_retrieval_even_when_abstaining(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    frozen_fixtures: None,
    dataset: EvalDataset,
    fixture_manifest: CorpusManifest,
) -> None:
    item = falcon_item(dataset)
    chunk = await restricted_memo_chunk(eval_settings, jwt_keypair, fixture_manifest)
    scripted = ScriptedLLM(
        [json.dumps({"answer": "The sources do not cover this question.", "claims": []})]
    )
    single = EvalDataset(dataset_version=dataset.dataset_version, items=[item])
    report = await do_run(
        eval_settings.model_copy(update={"rerank_enabled": True}),
        jwt_keypair,
        single,
        fixture_manifest,
        run_name="leaky-retrieval",
        tracer=RecordingTracer(),
        recorder=RecordingRunRecorder(),
        llm=scripted,
        reranker=LeakyReranker([chunk]),
    )
    assert report.passed is False
    assert report.metrics.acl_leak_rate == 1.0
    score = report.items[0]
    assert score.abstained is True
    assert score.abstention_correct is True  # abstained as expected...
    assert score.leaked is True  # ...but the restricted chunk was retrieved
    assert score.citation_count == 0


async def test_corpus_drift_fails_the_run_before_any_query(
    eval_settings: Settings,
    jwt_keypair: tuple[str, str],
    frozen_fixtures: None,
    smoke_dataset: EvalDataset,
    fixture_manifest: CorpusManifest,
) -> None:
    """Resolution is strict both ways and never mutates the corpus (so this
    test is order-independent): a live document outside the freeze scope —
    the leftover-proof-artifact scenario — and a frozen document missing
    from the live corpus both fail before any question is asked."""
    narrowed = fixture_manifest.model_copy(
        update={
            "documents": [
                d for d in fixture_manifest.documents if d.corpus_key != "memo-talent-retention"
            ]
        }
    )
    with pytest.raises(EvalRunError, match="outside the freeze"):
        await do_run(
            eval_settings,
            jwt_keypair,
            smoke_dataset,
            narrowed,
            run_name="drift",
            tracer=RecordingTracer(),
            recorder=RecordingRunRecorder(),
        )
    ghost = fixture_manifest.model_copy(
        update={
            "documents": [
                *fixture_manifest.documents,
                CorpusDocument(
                    corpus_key="ghost-doc",
                    sha256="c" * 64,
                    size_bytes=1,
                    title="ghost",
                    kind="memo",
                    visibility="restricted",
                    allowed_principals=["group:deal-confidential"],
                ),
            ]
        }
    )
    # Live visibility drifting from the freeze (e.g. an ACL grant) fails too.
    flipped = fixture_manifest.model_copy(
        update={
            "documents": [
                d.model_copy(update={"visibility": "tenant"})
                if d.corpus_key == "memo-project-falcon"
                else d
                for d in fixture_manifest.documents
            ]
        }
    )
    async with app_client(eval_settings) as client:
        insider = token_for("insider", jwt_keypair[0])
        with pytest.raises(EvalRunError, match="not present and ready"):
            await resolve_corpus(client, insider, ghost)
        with pytest.raises(EvalRunError, match="drifted from the freeze"):
            await resolve_corpus(client, insider, flipped)
