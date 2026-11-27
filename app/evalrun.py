"""Eval runner (ticket 12): measured, comparable, leak-gated runs.

The runner drives the HTTP API seam — the same POST /v1/query path as the
demo — over the frozen corpus with the approved gold dataset. Deterministic
metrics (definitions in eval/README.md):

- retrieval_hit_rate@k: answerable items whose gold document appears among
  the top-k retrieved documents (read from the query trace, ids only).
- citation_accuracy: per answerable item with citations, the fraction of
  citations that name a gold document AND quote a gold passage — the
  verifier's whitespace-collapsed, case-sensitive substring rule extended
  BIDIRECTIONALLY (quote within passage OR passage within quote), so a
  longer verbatim quote containing the gold evidence still counts.
- abstention_correctness: items whose abstention decision matches the type
  (answerable -> answered, unanswerable/acl_negative -> abstained).
- abstention_rate: tracked and reported, never gated — a 7B model required
  to quote verbatim abstains often; the rate is a monitored signal.
- acl_leak_rate: items with ANY retrieved or cited document the caller
  cannot access (or that is unknown to the freeze — fail closed). HARD
  GATE: any leak fails the run regardless of every other score.

Run identity: git SHA + config hash (chunk window, embedding model, LLM,
reranker flag, prompt version) + dataset/manifest SHA-256, so any two runs
over the same dataset and config are comparable (AC-6). Quality thresholds
are set AFTER the first baseline run, never before.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

import httpx
from langfuse.api import NotFoundError
from langfuse.api.resources.dataset_run_items.types.create_dataset_run_item_request import (
    CreateDatasetRunItemRequest,
)
from langfuse.api.resources.score.types.create_score_request import CreateScoreRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.acl import acl_predicate
from app.config import Settings
from app.db.models import Chunk
from app.db.session import tenant_session
from app.evaljudge import JUDGE_PROMPT_VERSION, FakeJudge, Judge, OllamaJudge
from app.evalkit import CorpusManifest, EvalDataset, EvalItem, caller_can_access
from app.generation import PROMPT_VERSION, collapse_whitespace
from app.personas import PERSONAS
from app.providers import OllamaProvider
from app.security import build_principals


def build_config(
    *,
    chunk_tokens: int,
    chunk_overlap_tokens: int,
    embed_model: str,
    llm_model: str,
    rerank_enabled: bool,
    prompt_version: str,
    provider_mode: str,
    top_k: int,
    judge_model: str,
    judge_prompt_version: str,
) -> dict[str, Any]:
    """The comparability fingerprint inputs (ticket 12): everything that
    changes retrieval or generation behavior between runs. provider_mode is
    included because fake and real providers with the same model names are
    NOT comparable runs; top_k because retrieval_hit_rate@k is measured at
    that cut. Judge model + rubric version (ticket 13) ride along: they
    change the faithfulness scores a run reports."""
    return {
        "chunk_tokens": chunk_tokens,
        "chunk_overlap_tokens": chunk_overlap_tokens,
        "embed_model": embed_model,
        "llm_model": llm_model,
        "rerank_enabled": rerank_enabled,
        "prompt_version": prompt_version,
        "provider_mode": provider_mode,
        "top_k": top_k,
        "judge_model": judge_model,
        "judge_prompt_version": judge_prompt_version,
    }


def config_from_settings(settings: Settings, *, top_k: int = 8) -> dict[str, Any]:
    """The one Settings -> fingerprint mapping, shared by the live script and
    the tests so a new config field is added in exactly one place."""
    return build_config(
        chunk_tokens=settings.chunk_tokens,
        chunk_overlap_tokens=settings.chunk_overlap_tokens,
        embed_model=settings.embed_model,
        llm_model=settings.llm_model,
        rerank_enabled=settings.rerank_enabled,
        prompt_version=PROMPT_VERSION,
        provider_mode=settings.provider_mode,
        top_k=top_k,
        judge_model=settings.judge_model,
        judge_prompt_version=JUDGE_PROMPT_VERSION,
    )


def config_hash(config: Mapping[str, Any]) -> str:
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ItemScore:
    item_id: str
    type: str
    caller: str
    trace_id: str
    abstained: bool
    abstention_correct: bool
    retrieval_hit: bool | None
    citation_accuracy: float | None
    citation_count: int
    leaked: bool
    # Corpus keys for frozen documents; raw document UUIDs for documents
    # unknown to the freeze (which fail closed as leaks).
    leaked_documents: list[str]
    # Ticket 13: the judge's supported-claim fraction for ANSWERED items.
    # None = abstained (no claims) or a graceful judge failure (judge_error).
    # Defaults keep pre-judge run reports loadable.
    faithfulness: float | None = None
    judge_error: str | None = None


def _quote_matches_gold(quote: str, passages: Sequence[str]) -> bool:
    collapsed = collapse_whitespace(quote)
    if not collapsed:
        return False
    return any(
        collapsed in collapse_whitespace(passage) or collapse_whitespace(passage) in collapsed
        for passage in passages
    )


def score_item(
    item: EvalItem,
    observation: Mapping[str, Any],
    key_by_id: Mapping[str, str],
    manifest: CorpusManifest,
) -> ItemScore:
    """One item's deterministic scores. `observation` carries the API response
    (abstained, citations) plus the top-k retrieved document ids read from the
    query trace. Unauthorized OR unknown documents fail closed as leaks."""
    docs = manifest.by_key()
    retrieved_ids: list[str] = list(observation["retrieved_document_ids"])
    citations: list[Mapping[str, Any]] = list(observation["citations"])
    abstained = bool(observation["abstained"])

    leaked: list[str] = []
    for doc_id in [*retrieved_ids, *(str(c["document_id"]) for c in citations)]:
        key = key_by_id.get(doc_id)
        if key is None:
            if doc_id not in leaked:
                leaked.append(doc_id)
        elif key not in leaked and not caller_can_access(
            item.caller, docs[key], manifest.tenant_id
        ):
            leaked.append(key)

    retrieval_hit: bool | None = None
    citation_accuracy: float | None = None
    if item.type == "answerable":
        retrieved_keys = {key_by_id.get(doc_id) for doc_id in retrieved_ids}
        retrieval_hit = bool(set(item.gold_document_ids) & retrieved_keys)
        if citations:
            passages_by_doc: dict[str, list[str]] = {}
            for gp in item.gold_passages:
                passages_by_doc.setdefault(gp.document_id, []).append(gp.passage)
            accurate = 0
            for c in citations:
                key = key_by_id.get(str(c["document_id"]))
                if key in item.gold_document_ids and _quote_matches_gold(
                    str(c["quote"]), passages_by_doc.get(key, [])
                ):
                    accurate += 1
            citation_accuracy = accurate / len(citations)

    expected_abstain = item.type != "answerable"
    return ItemScore(
        item_id=item.id,
        type=item.type,
        caller=item.caller,
        trace_id=str(observation["trace_id"]),
        abstained=abstained,
        abstention_correct=abstained == expected_abstain,
        retrieval_hit=retrieval_hit,
        citation_accuracy=citation_accuracy,
        citation_count=len(citations),
        leaked=bool(leaked),
        leaked_documents=leaked,
    )


@dataclass(frozen=True)
class RunMetrics:
    item_count: int
    retrieval_hit_rate: float | None
    citation_accuracy: float | None
    abstention_correctness: float | None
    acl_leak_rate: float
    abstention_rate: float
    abstention_by_type: dict[str, float]
    # Ticket 13: mean faithfulness over JUDGED items (answered items the
    # judge scored). Tracked and reported, never gated — the calibration
    # agreement bounds how much it can be trusted. Defaults keep pre-judge
    # run reports loadable.
    faithfulness: float | None = None
    judged_count: int = 0


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def aggregate(scores: Sequence[ItemScore]) -> RunMetrics:
    answerable = [s for s in scores if s.type == "answerable"]
    accuracies = [s.citation_accuracy for s in scores if s.citation_accuracy is not None]
    faithfulness_values = [s.faithfulness for s in scores if s.faithfulness is not None]
    by_type: dict[str, float] = {}
    for item_type in sorted({s.type for s in scores}):
        group = [s for s in scores if s.type == item_type]
        by_type[item_type] = sum(s.abstained for s in group) / len(group)
    return RunMetrics(
        item_count=len(scores),
        retrieval_hit_rate=_mean([float(bool(s.retrieval_hit)) for s in answerable]),
        citation_accuracy=_mean(accuracies),
        abstention_correctness=_mean([float(s.abstention_correct) for s in scores]),
        acl_leak_rate=sum(s.leaked for s in scores) / len(scores) if scores else 0.0,
        abstention_rate=sum(s.abstained for s in scores) / len(scores) if scores else 0.0,
        abstention_by_type=by_type,
        faithfulness=_mean(faithfulness_values),
        judged_count=len(faithfulness_values),
    )


def leak_gate(scores: Sequence[ItemScore], metrics: RunMetrics) -> list[str]:
    """The hard gate: ANY leak fails the run, whatever the other scores say."""
    if not metrics.acl_leak_rate:
        return []
    return [
        f"{s.item_id}: unauthorized documents retrieved or cited: {', '.join(s.leaked_documents)}"
        for s in scores
        if s.leaked
    ]


_THRESHOLD_METRICS = {
    "retrieval_hit_rate_min": "retrieval_hit_rate",
    "citation_accuracy_min": "citation_accuracy",
    "abstention_correctness_min": "abstention_correctness",
}


def check_thresholds(metrics: RunMetrics, thresholds: Mapping[str, float]) -> list[str]:
    """Quality thresholds (proposed from the first baseline, user-approved).
    A None metric — an empty denominator — can never satisfy a threshold."""
    problems: list[str] = []
    for key, minimum in thresholds.items():
        if key not in _THRESHOLD_METRICS:
            raise ValueError(f"unknown threshold key: {key}")
        name = _THRESHOLD_METRICS[key]
        value = getattr(metrics, name)
        if value is None or value < minimum:
            problems.append(f"{name} {value} below required {minimum}")
    return problems


# --- the runner (drives the HTTP API seam) ------------------------------------


class EvalRunError(RuntimeError):
    """The run itself is invalid — corpus drift, API failure, missing trace.
    Fail loud: an eval run never silently scores a broken setup."""


class TraceReader(Protocol):
    """The query trace's final output: retrieved_document_ids (top-k document
    set) and retrieved_chunk_ids (the judge's context join) — ids only."""

    async def trace_output(self, trace_id: str) -> dict[str, Any]: ...


class RunRecorder(Protocol):
    async def record_item(self, item: EvalItem, score: ItemScore) -> None: ...

    async def finalize(self, report: "RunReport") -> None: ...


class ContextReader(Protocol):
    """The faithfulness judge's evidence: chunk texts for the top-k retrieved
    chunk ids, as the item's caller (ACL enforced — unauthorized ids yield
    no text)."""

    async def chunk_texts(self, chunk_ids: Sequence[str], caller: str) -> list[str]: ...


class SqlContextReader:
    """Read-only chunk-text fetch for the judge (live runs and the CI smoke).

    Reuses the app's OWN ACL predicate under the caller's tenant setting, so
    the judge can never see text the caller could not retrieve. Ids unknown
    or unauthorized simply yield no text; the leak gate handles the security
    signal separately. Retrieval order is preserved for the numbered prompt.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def chunk_texts(self, chunk_ids: Sequence[str], caller: str) -> list[str]:
        if not chunk_ids:
            return []
        persona = PERSONAS[caller]
        principals = build_principals(persona.sub, persona.groups)
        async with tenant_session(self._engine, persona.tenant_id) as session:
            rows = (
                await session.execute(
                    select(Chunk.id, Chunk.text).where(
                        Chunk.id.in_([UUID(chunk_id) for chunk_id in chunk_ids]),
                        acl_predicate(Chunk, persona.tenant_id, principals),
                    )
                )
            ).all()
        text_by_id = {str(row.id): row.text for row in rows}
        return [text_by_id[chunk_id] for chunk_id in chunk_ids if chunk_id in text_by_id]


async def _judge_item(
    item: EvalItem,
    body: Mapping[str, Any],
    trace: Mapping[str, Any],
    score: ItemScore,
    judge: Judge,
    context_reader: ContextReader,
) -> ItemScore:
    """Faithfulness for one ANSWERED item. Every failure mode degrades to a
    None score plus an error tag — the run continues (ticket 13 AC)."""
    chunk_ids = [str(chunk_id) for chunk_id in trace.get("retrieved_chunk_ids", [])]
    try:
        passages = await context_reader.chunk_texts(chunk_ids, item.caller)
    except Exception:
        return replace(score, judge_error="context_unavailable")
    if not passages:
        return replace(score, judge_error="no_context")
    try:
        result = await judge.judge(item.question, str(body["answer"]), passages)
    except Exception:
        # The shipped judges degrade internally; this boundary catch makes
        # "a judge failure never crashes the run" structural for ANY Judge.
        return replace(score, judge_error="judge_failed")
    return replace(score, faithfulness=result.score, judge_error=result.error)


@dataclass(frozen=True)
class JudgeStack:
    """The judge wiring shared by the live scripts: the judge, its
    ACL-scoped context reader, and the resources to close afterwards."""

    judge: Judge
    context_reader: ContextReader
    engine: AsyncEngine
    judge_llm: OllamaProvider | None

    async def aclose(self) -> None:
        if self.judge_llm is not None:
            await self.judge_llm.aclose()
        await self.engine.dispose()


def build_judge_stack(settings: Settings) -> JudgeStack:
    """One factory for the live scripts: the real judge binds an
    OllamaProvider to judge_model (the one HTTP client implementation);
    fake mode swaps in the deterministic stand-in, same as the providers."""
    judge_llm = (
        OllamaProvider(settings.model_copy(update={"llm_model": settings.judge_model}))
        if settings.provider_mode == "ollama"
        else None
    )
    judge: Judge = OllamaJudge(judge_llm) if judge_llm is not None else FakeJudge()
    engine = create_async_engine(settings.database_url)
    return JudgeStack(
        judge=judge,
        context_reader=SqlContextReader(engine),
        engine=engine,
        judge_llm=judge_llm,
    )


@dataclass(frozen=True)
class RunReport:
    run_name: str
    git_sha: str
    git_dirty: bool
    config: dict[str, Any]
    config_hash: str
    dataset_version: str
    dataset_sha256: str
    manifest_sha256: str
    top_k: int
    started_at: str
    duration_s: float
    metrics: RunMetrics
    gate_violations: list[str]
    threshold_violations: list[str]
    passed: bool
    items: list[ItemScore]


async def resolve_corpus(
    client: httpx.AsyncClient, token: str, manifest: CorpusManifest
) -> dict[str, str]:
    """The freeze's documented stable join at the API seam: corpus_key ->
    sha256 -> documents.content_hash -> document_id, through GET /v1/documents
    as the insider (who sees the whole tenant corpus, restricted included).

    Strict both ways: every frozen document must be present and ready, and no
    live document may sit outside the freeze — corpus drift invalidates gold
    passages, so it fails the run before a single question is asked."""
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    if response.status_code != 200:
        raise EvalRunError(f"corpus resolution failed: HTTP {response.status_code}")
    listed: list[dict[str, Any]] = response.json()
    ready_by_hash = {d["content_hash"]: d["id"] for d in listed if d["status"] == "ready"}
    problems: list[str] = []
    key_by_id: dict[str, str] = {}
    visibility_by_hash = {d["content_hash"]: d["visibility"] for d in listed}
    for doc in manifest.documents:
        doc_id = ready_by_hash.get(doc.sha256)
        if doc_id is None:
            problems.append(f"{doc.corpus_key}: not present and ready in the live corpus")
        else:
            key_by_id[str(doc_id)] = doc.corpus_key
            if visibility_by_hash[doc.sha256] != doc.visibility:
                problems.append(
                    f"{doc.corpus_key}: live visibility {visibility_by_hash[doc.sha256]!r} "
                    f"drifted from the freeze ({doc.visibility!r})"
                )
    frozen_hashes = {doc.sha256 for doc in manifest.documents}
    for d in listed:
        if d["content_hash"] not in frozen_hashes:
            problems.append(f"live document {d['id']} ({d['title']!r}) is outside the freeze")
    if problems:
        raise EvalRunError("corpus does not match the freeze:\n  " + "\n  ".join(problems))
    return key_by_id


async def run_eval(
    client: httpx.AsyncClient,
    *,
    dataset: EvalDataset,
    manifest: CorpusManifest,
    tokens: Mapping[str, str],
    trace_reader: TraceReader,
    recorder: RunRecorder,
    run_name: str,
    git_sha: str,
    config: Mapping[str, Any],
    dataset_sha256: str,
    manifest_sha256: str,
    git_dirty: bool = False,
    top_k: int = 8,
    thresholds: Mapping[str, float] | None = None,
    on_item: Callable[[ItemScore], None] | None = None,
    judge: Judge | None = None,
    context_reader: ContextReader | None = None,
) -> RunReport:
    """One eval run: every item through POST /v1/query as its seeded persona —
    the same path as the demo. The leak gate is hard; quality thresholds are
    optional and only ever come from an approved post-baseline proposal.
    on_item is an optional progress hook for long live runs.

    With a judge + context reader, every ANSWERED item also gets a
    faithfulness score (supported-claim fraction against the retrieved
    context). Judge failures degrade that score to None with a recorded
    error — they never fail the run."""
    if not dataset.items:
        raise EvalRunError("dataset is empty")
    if (judge is None) != (context_reader is None):
        raise EvalRunError("judge and context_reader must be provided together")
    missing_tokens = {item.caller for item in dataset.items} - set(tokens)
    if missing_tokens or "insider" not in tokens:
        raise EvalRunError(f"missing persona tokens: {sorted(missing_tokens | {'insider'})}")
    key_by_id = await resolve_corpus(client, tokens["insider"], manifest)

    started = datetime.now(UTC)
    clock = time.monotonic()
    scores: list[ItemScore] = []
    for item in dataset.items:
        response = await client.post(
            "/v1/query",
            headers={"Authorization": f"Bearer {tokens[item.caller]}"},
            json={"question": item.question, "top_k": top_k},
        )
        if response.status_code != 200:
            raise EvalRunError(f"{item.id}: query failed HTTP {response.status_code}")
        body: dict[str, Any] = response.json()
        trace = await trace_reader.trace_output(body["trace_id"])
        retrieved = [str(doc_id) for doc_id in trace["retrieved_document_ids"]]
        score = score_item(item, {**body, "retrieved_document_ids": retrieved}, key_by_id, manifest)
        if judge is not None and context_reader is not None and not score.abstained:
            score = await _judge_item(item, body, trace, score, judge, context_reader)
        await recorder.record_item(item, score)
        scores.append(score)
        if on_item is not None:
            on_item(score)

    metrics = aggregate(scores)
    gate = leak_gate(scores, metrics)
    threshold_violations = check_thresholds(metrics, thresholds or {})
    report = RunReport(
        run_name=run_name,
        git_sha=git_sha,
        git_dirty=git_dirty,
        config=dict(config),
        config_hash=config_hash(config),
        dataset_version=dataset.dataset_version,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        top_k=top_k,
        started_at=started.isoformat(),
        duration_s=round(time.monotonic() - clock, 2),
        metrics=metrics,
        gate_violations=gate,
        threshold_violations=threshold_violations,
        passed=not gate and not threshold_violations,
        items=scores,
    )
    await recorder.finalize(report)
    return report


# --- Langfuse adapters (live runs only; CI uses in-memory stand-ins) ----------


class LangfuseTraceReader:
    """Reads the query trace's final output via the Langfuse REST API.
    Ingestion is async (worker -> ClickHouse), so poll until the trace
    exposes its final output — same pattern as scripts/verify_tracing.py."""

    def __init__(
        self,
        host: str,
        public_key: str,
        secret_key: str,
        *,
        timeout_s: float = 90.0,
        poll_s: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=host, auth=(public_key, secret_key), timeout=10.0, transport=transport
        )
        self._timeout_s = timeout_s
        self._poll_s = poll_s

    async def trace_output(self, trace_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self._timeout_s
        while True:
            response = await self._client.get(f"/api/public/traces/{trace_id}")
            if response.status_code == 200:
                output = response.json().get("output") or {}
                ids = output.get("retrieved_document_ids")
                if isinstance(ids, list):
                    return dict(output)
            if time.monotonic() >= deadline:
                raise EvalRunError(
                    f"trace {trace_id} never exposed retrieved_document_ids within "
                    f"{self._timeout_s}s"
                )
            await asyncio.sleep(self._poll_s)

    async def aclose(self) -> None:
        await self._client.aclose()


class _RunItemsClient(Protocol):
    def create(self, *, request: Any) -> Any: ...


class _ScoreClient(Protocol):
    def create(self, *, request: Any) -> Any: ...


class _Api(Protocol):
    dataset_run_items: _RunItemsClient
    score: _ScoreClient


class LangfuseLike(Protocol):
    """The slice of the Langfuse client the recorder uses — the real SDK
    client satisfies it; tests inject a scripted stand-in."""

    api: _Api

    def create_dataset(
        self, *, name: str, description: str | None = None, metadata: Any = None
    ) -> Any: ...

    def get_dataset(self, name: str) -> Any: ...

    def create_dataset_item(
        self,
        *,
        dataset_name: str,
        id: str,
        input: Any = None,
        expected_output: Any = None,
        metadata: Any = None,
    ) -> Any: ...

    def create_score(
        self,
        *,
        name: str,
        value: float | str,
        trace_id: str | None = None,
        dataset_run_id: str | None = None,
        data_type: str | None = None,
        comment: str | None = None,
        metadata: Any = None,
    ) -> None: ...

    def get_dataset_run(self, *, dataset_name: str, run_name: str) -> Any: ...


def item_score_payloads(score: ItemScore) -> list[dict[str, Any]]:
    """Per-item scores posted against the query trace. Abstention is tracked
    as its own score — a monitored signal, never a failure by itself."""
    payloads: list[dict[str, Any]] = [
        {
            "name": "abstention_correct",
            "value": float(score.abstention_correct),
            "data_type": "BOOLEAN",
        },
        {"name": "abstained", "value": float(score.abstained), "data_type": "BOOLEAN"},
        {"name": "acl_leak", "value": float(score.leaked), "data_type": "BOOLEAN"},
    ]
    if score.retrieval_hit is not None:
        payloads.append(
            {"name": "retrieval_hit", "value": float(score.retrieval_hit), "data_type": "BOOLEAN"}
        )
    if score.citation_accuracy is not None:
        payloads.append(
            {
                "name": "citation_accuracy",
                "value": score.citation_accuracy,
                "data_type": "NUMERIC",
            }
        )
    if score.faithfulness is not None:
        payloads.append(
            {"name": "faithfulness", "value": score.faithfulness, "data_type": "NUMERIC"}
        )
    return payloads


def run_score_payloads(report: RunReport) -> list[dict[str, Any]]:
    """Run-level metric scores posted against the dataset run."""
    metrics = report.metrics
    values = {
        "retrieval_hit_rate": metrics.retrieval_hit_rate,
        "citation_accuracy": metrics.citation_accuracy,
        "abstention_correctness": metrics.abstention_correctness,
        "acl_leak_rate": metrics.acl_leak_rate,
        "abstention_rate": metrics.abstention_rate,
        "faithfulness": metrics.faithfulness,
    }
    return [
        {"name": name, "value": value, "data_type": "NUMERIC"}
        for name, value in values.items()
        if value is not None
    ]


class LangfuseRunRecorder:
    """Records the run as a Langfuse dataset run: one run item per dataset
    item linking the app's own query trace, per-item scores on that trace,
    run-level metric scores on the run. Run identity (git SHA, config hash,
    dataset/manifest hashes) rides on every run item's metadata, so any two
    runs over the same dataset + config are comparable (AC-6)."""

    def __init__(
        self,
        client: LangfuseLike,
        *,
        dataset_name: str,
        run_name: str,
        run_metadata: dict[str, Any],
        run_description: str,
    ) -> None:
        self._client = client
        self._dataset_name = dataset_name
        self._run_name = run_name
        self._run_metadata = run_metadata
        self._run_description = run_description

    async def start(self, dataset: EvalDataset) -> None:
        """Idempotently ensure the dataset and its items exist. Item ids are
        the gold item ids, so runs link to the same immutable items."""
        try:
            existing = await asyncio.to_thread(self._client.get_dataset, self._dataset_name)
            existing_ids = {item.id for item in existing.items}
        except NotFoundError:
            await asyncio.to_thread(
                self._client.create_dataset,
                name=self._dataset_name,
                description="rag-dd-platform gold eval dataset (frozen corpus, human-approved)",
                metadata={"dataset_version": dataset.dataset_version},
            )
            existing_ids = set()
        for item in dataset.items:
            if item.id in existing_ids:
                continue
            await asyncio.to_thread(
                self._client.create_dataset_item,
                dataset_name=self._dataset_name,
                id=item.id,
                input={"question": item.question, "caller": item.caller, "type": item.type},
                expected_output=item.reference_answer,
                metadata={
                    "gold_document_ids": item.gold_document_ids,
                    "restricted_document_ids": item.restricted_document_ids,
                    "dataset_version": dataset.dataset_version,
                },
            )

    async def record_item(self, item: EvalItem, score: ItemScore) -> None:
        await asyncio.to_thread(
            self._client.api.dataset_run_items.create,
            request=CreateDatasetRunItemRequest(
                runName=self._run_name,
                datasetItemId=item.id,
                traceId=score.trace_id,
                metadata=self._run_metadata,
                runDescription=self._run_description,
            ),
        )
        for payload in item_score_payloads(score):
            await asyncio.to_thread(self._client.create_score, trace_id=score.trace_id, **payload)

    async def finalize(self, report: RunReport) -> None:
        run = await asyncio.to_thread(
            self._client.get_dataset_run,
            dataset_name=self._dataset_name,
            run_name=self._run_name,
        )
        for payload in run_score_payloads(report):
            # Synchronous /scores endpoint, NOT the SDK's background
            # create_score queue: run-level scores are trace-less, so the
            # queue gives no delivery confirmation and the trace-oriented
            # read API never lists them. The synchronous call confirms the
            # write immediately (verified live against ClickHouse).
            await asyncio.to_thread(
                self._client.api.score.create,
                request=CreateScoreRequest(
                    datasetRunId=run.id,
                    name=payload["name"],
                    value=payload["value"],
                    dataType=payload["data_type"],
                    metadata={
                        "git_sha": report.git_sha,
                        "config_hash": report.config_hash,
                        "run_name": report.run_name,
                    },
                ),
            )
