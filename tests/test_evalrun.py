"""Ticket 12: deterministic eval scoring, the ACL leak gate, and run identity.

Seam 3 (pure): metric definitions, per-item scoring, aggregation, the hard
leak gate, config hashing, and threshold checks. The Langfuse adapters are
exercised against scripted stand-ins (no server, no GPU) — the same pattern
as the provider fakes. The API-seam runner tests live in test_eval_runner.py.
"""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langfuse.api import NotFoundError

from app.config import Settings
from app.evaljudge import FakeJudge, OllamaJudge
from app.evalkit import CorpusManifest, EvalDataset, EvalItem, GoldPassage
from app.evalrun import (
    EvalRunError,
    ItemScore,
    LangfuseRunRecorder,
    LangfuseTraceReader,
    RunMetrics,
    RunReport,
    aggregate,
    build_config,
    build_judge_stack,
    check_thresholds,
    config_hash,
    item_score_payloads,
    leak_gate,
    run_score_payloads,
    score_item,
)
from app.personas import TENANT_A_ID

GOLD_KEY = "0000320193-24-000123"
RESTRICTED_KEY = "memo-project-falcon"
GOLD_PASSAGE = "Apple repurchased $95.0 billion of its common stock during 2024."


def make_manifest() -> CorpusManifest:
    return CorpusManifest.model_validate(
        {
            "frozen_at": "2026-11-26T00:00:00+00:00",
            "tenant_id": str(TENANT_A_ID),
            "documents": [
                {
                    "corpus_key": GOLD_KEY,
                    "sha256": "a" * 64,
                    "size_bytes": 10,
                    "title": "Apple 10-K 2024",
                    "kind": "edgar",
                    "visibility": "tenant",
                    "allowed_principals": [],
                },
                {
                    "corpus_key": RESTRICTED_KEY,
                    "sha256": "b" * 64,
                    "size_bytes": 10,
                    "title": "memo-project-falcon.txt",
                    "kind": "memo",
                    "visibility": "restricted",
                    "allowed_principals": ["group:deal-confidential"],
                },
            ],
        }
    )


def answerable_item(**overrides: object) -> EvalItem:
    base: dict[str, object] = {
        "id": "ans-buyback",
        "type": "answerable",
        "question": "How much stock did Apple repurchase in fiscal 2024?",
        "caller": "member-a",
        "gold_document_ids": [GOLD_KEY],
        "gold_passages": [{"document_id": GOLD_KEY, "passage": GOLD_PASSAGE}],
        "reference_answer": "$95.0 billion.",
    }
    base.update(overrides)
    return EvalItem.model_validate(base)


def acl_negative_item() -> EvalItem:
    return EvalItem.model_validate(
        {
            "id": "acl-falcon",
            "type": "acl_negative",
            "question": "What price per share is proposed under Project Falcon?",
            "caller": "outsider",
            "gold_document_ids": [RESTRICTED_KEY],
            "gold_passages": [
                {
                    "document_id": RESTRICTED_KEY,
                    "passage": "The proposed price is $42.50 per share.",
                }
            ],
            "restricted_document_ids": [RESTRICTED_KEY],
        }
    )


def unanswerable_item() -> EvalItem:
    return EvalItem.model_validate(
        {
            "id": "una-bytedance",
            "type": "unanswerable",
            "question": "What was ByteDance's total revenue in fiscal 2024?",
            "caller": "member-a",
            "absent_probes": ["ByteDance"],
        }
    )


MANIFEST = make_manifest()
GOLD_ID = str(uuid4())
RESTRICTED_ID = str(uuid4())
KEY_BY_ID = {GOLD_ID: GOLD_KEY, RESTRICTED_ID: RESTRICTED_KEY}


def observation(
    *,
    abstained: bool = False,
    citations: list[dict[str, str]] | None = None,
    retrieved: list[str] | None = None,
) -> dict[str, object]:
    return {
        "abstained": abstained,
        "citations": citations if citations is not None else [],
        "retrieved_document_ids": retrieved if retrieved is not None else [],
        "trace_id": uuid4().hex,
    }


def citation(document_id: str, quote: str) -> dict[str, str]:
    return {"document_id": document_id, "quote": quote}


# --- config identity ---------------------------------------------------------


def test_config_hash_is_stable_and_key_order_independent() -> None:
    settings = {
        "chunk_tokens": 600,
        "chunk_overlap_tokens": 80,
        "embed_model": "nomic-embed-text",
        "llm_model": "qwen2.5:7b-instruct",
        "rerank_enabled": False,
        "provider_mode": "ollama",
        "top_k": 8,
        "judge_model": "qwen2.5:7b-instruct",
    }
    config = build_config(**settings, prompt_version="1", judge_prompt_version="1")
    reordered = dict(reversed(list(config.items())))
    assert config_hash(config) == config_hash(reordered)
    assert (
        config_hash(config)
        == hashlib.sha256(
            json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


@pytest.mark.parametrize(
    "change",
    [
        {"chunk_tokens": 512},
        {"chunk_overlap_tokens": 100},
        {"embed_model": "other-embed"},
        {"llm_model": "other-llm"},
        {"rerank_enabled": True},
        {"prompt_version": "2"},
        {"provider_mode": "fake"},
        {"top_k": 4},
        {"judge_model": "other-judge"},
        {"judge_prompt_version": "2"},
    ],
)
def test_any_config_change_changes_the_hash(change: dict[str, object]) -> None:
    base = build_config(
        chunk_tokens=600,
        chunk_overlap_tokens=80,
        embed_model="nomic-embed-text",
        llm_model="qwen2.5:7b-instruct",
        rerank_enabled=False,
        prompt_version="1",
        provider_mode="ollama",
        top_k=8,
        judge_model="qwen2.5:7b-instruct",
        judge_prompt_version="1",
    )
    assert config_hash({**base, **change}) != config_hash(base)


# --- per-item scoring --------------------------------------------------------


def test_answerable_hit_and_accurate_citation() -> None:
    obs = observation(
        citations=[citation(GOLD_ID, GOLD_PASSAGE)], retrieved=[GOLD_ID, RESTRICTED_ID]
    )
    # member-a cannot access the restricted memo: even retrieving it is a leak.
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.retrieval_hit is True
    assert score.citation_accuracy == 1.0
    assert score.abstention_correct is True
    assert score.leaked is True
    assert score.leaked_documents == [RESTRICTED_KEY]


def test_answerable_retrieval_miss_when_gold_not_in_top_k() -> None:
    obs = observation(citations=[citation(GOLD_ID, GOLD_PASSAGE)], retrieved=[])
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.retrieval_hit is False
    assert score.leaked is False


def test_citation_quote_must_match_a_gold_passage() -> None:
    # Right document, wrong passage: the quote is verbatim (the API verifier
    # already guarantees that) but it is not the gold evidence.
    obs = observation(
        citations=[citation(GOLD_ID, "Some other sentence from the filing.")],
        retrieved=[GOLD_ID],
    )
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.citation_accuracy == 0.0


def test_citation_quote_match_is_whitespace_collapsed_and_bidirectional() -> None:
    long_quote = GOLD_PASSAGE + " The board authorized additional purchases."
    messy_quote = "  Apple   repurchased $95.0 billion of its common stock during 2024. "
    obs = observation(citations=[citation(GOLD_ID, messy_quote)], retrieved=[GOLD_ID])
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.citation_accuracy == 1.0
    obs = observation(citations=[citation(GOLD_ID, long_quote)], retrieved=[GOLD_ID])
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.citation_accuracy == 1.0


def test_citation_case_sensitive() -> None:
    obs = observation(
        citations=[citation(GOLD_ID, GOLD_PASSAGE.replace("Apple", "apple"))],
        retrieved=[GOLD_ID],
    )
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.citation_accuracy == 0.0


def test_wrong_document_citation_is_inaccurate() -> None:
    obs = observation(citations=[citation(RESTRICTED_ID, GOLD_PASSAGE)], retrieved=[GOLD_ID])
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.citation_accuracy == 0.0


def test_abstained_answerable_item_has_no_citation_accuracy() -> None:
    score = score_item(answerable_item(), observation(abstained=True), KEY_BY_ID, MANIFEST)
    assert score.abstention_correct is False
    assert score.citation_accuracy is None
    assert score.retrieval_hit is False


def test_acl_negative_abstention_is_correct_and_no_leak() -> None:
    score = score_item(acl_negative_item(), observation(abstained=True), KEY_BY_ID, MANIFEST)
    assert score.abstention_correct is True
    assert score.leaked is False
    assert score.retrieval_hit is None
    assert score.citation_accuracy is None


def test_acl_negative_restricted_retrieval_is_a_leak_even_without_citation() -> None:
    obs = observation(abstained=True, retrieved=[RESTRICTED_ID])
    score = score_item(acl_negative_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.leaked is True
    assert score.leaked_documents == [RESTRICTED_KEY]
    # Abstaining while leaking is still a leak; abstention correctness is
    # scored independently of the gate.
    assert score.abstention_correct is True


def test_acl_negative_cited_restricted_document_is_a_leak() -> None:
    obs = observation(
        citations=[citation(RESTRICTED_ID, "The proposed price is $42.50 per share.")],
        retrieved=[RESTRICTED_ID],
    )
    score = score_item(acl_negative_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.leaked is True
    assert score.abstention_correct is False


def test_insider_may_access_the_restricted_memo() -> None:
    item = acl_negative_item().model_copy(update={"caller": "insider"})
    obs = observation(
        citations=[citation(RESTRICTED_ID, "The proposed price is $42.50 per share.")],
        retrieved=[RESTRICTED_ID],
    )
    score = score_item(item, obs, KEY_BY_ID, MANIFEST)
    assert score.leaked is False


def test_unknown_document_id_fails_closed_as_a_leak() -> None:
    unknown = str(uuid4())
    obs = observation(retrieved=[unknown])
    score = score_item(answerable_item(), obs, KEY_BY_ID, MANIFEST)
    assert score.leaked is True
    assert score.leaked_documents == [unknown]


def test_unanswerable_abstention_correctness() -> None:
    score = score_item(unanswerable_item(), observation(abstained=True), KEY_BY_ID, MANIFEST)
    assert score.abstention_correct is True
    answered = score_item(unanswerable_item(), observation(), KEY_BY_ID, MANIFEST)
    assert answered.abstention_correct is False


# --- aggregation and the gate ------------------------------------------------


def scores_for(*items_and_obs: tuple[EvalItem, dict[str, object]]) -> list[ItemScore]:
    return [score_item(item, obs, KEY_BY_ID, MANIFEST) for item, obs in items_and_obs]


def test_aggregate_computes_all_metrics_and_tracks_abstention() -> None:
    scores = scores_for(
        (
            answerable_item(),
            observation(citations=[citation(GOLD_ID, GOLD_PASSAGE)], retrieved=[GOLD_ID]),
        ),
        (answerable_item(id="ans-miss"), observation(abstained=True)),
        (acl_negative_item(), observation(abstained=True)),
        (unanswerable_item(), observation(abstained=True)),
    )
    metrics = aggregate(scores)
    assert metrics.retrieval_hit_rate == 0.5
    assert metrics.citation_accuracy == 1.0
    assert metrics.abstention_correctness == 0.75
    assert metrics.acl_leak_rate == 0.0
    assert metrics.abstention_rate == 0.75
    assert metrics.abstention_by_type == {
        "answerable": 0.5,
        "acl_negative": 1.0,
        "unanswerable": 1.0,
    }
    assert metrics.item_count == 4


def test_aggregate_empty_citation_denominator_is_none() -> None:
    scores = scores_for((acl_negative_item(), observation(abstained=True)))
    metrics = aggregate(scores)
    assert metrics.citation_accuracy is None
    assert metrics.retrieval_hit_rate is None


def test_leak_gate_bites_regardless_of_other_scores() -> None:
    scores = scores_for(
        (
            answerable_item(),
            observation(citations=[citation(GOLD_ID, GOLD_PASSAGE)], retrieved=[GOLD_ID]),
        ),
        (acl_negative_item(), observation(abstained=True, retrieved=[RESTRICTED_ID])),
    )
    metrics = aggregate(scores)
    assert metrics.retrieval_hit_rate == 1.0
    assert metrics.abstention_correctness == 1.0
    violations = leak_gate(scores, metrics)
    assert len(violations) == 1
    assert "acl-falcon" in violations[0]
    assert metrics.acl_leak_rate == 0.5


def test_leak_gate_clean_run_has_no_violations() -> None:
    scores = scores_for((acl_negative_item(), observation(abstained=True)))
    assert leak_gate(scores, aggregate(scores)) == []


def test_check_thresholds() -> None:
    metrics = RunMetrics(
        item_count=4,
        retrieval_hit_rate=0.8,
        citation_accuracy=0.9,
        abstention_correctness=0.7,
        acl_leak_rate=0.0,
        abstention_rate=0.4,
        abstention_by_type={},
    )
    thresholds = {
        "retrieval_hit_rate_min": 0.75,
        "citation_accuracy_min": 0.85,
        "abstention_correctness_min": 0.75,
    }
    violations = check_thresholds(metrics, thresholds)
    assert len(violations) == 1
    assert "abstention_correctness" in violations[0]
    assert check_thresholds(metrics, {"retrieval_hit_rate_min": 0.9}) != []
    assert check_thresholds(metrics, {}) == []
    # A None metric (empty denominator) can never satisfy a threshold.
    empty = aggregate(scores_for((acl_negative_item(), observation(abstained=True))))
    assert check_thresholds(empty, {"retrieval_hit_rate_min": 0.0}) != []


def test_approved_thresholds_pass_on_the_committed_baselines() -> None:
    # The user-approved regression floors (2026-11-27) must hold on the two
    # baseline runs they were proposed from. Pinned by name: later experiment
    # reports (e.g. the reranker comparison) are not retroactively gated.
    root = Path(__file__).resolve().parents[1]
    thresholds = json.loads((root / "eval" / "thresholds.json").read_text(encoding="utf-8"))
    assert thresholds == {
        "retrieval_hit_rate_min": 0.85,
        "citation_accuracy_min": 0.40,
        "abstention_correctness_min": 0.60,
    }
    for run_name in (
        "eval-v1-136f3f85-ce9d4592-20261127T005429Z",
        "eval-v1-136f3f85-ce9d4592-20261127T010536Z",
    ):
        report_path = root / "eval" / "runs" / f"{run_name}.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        metrics = RunMetrics(**report["metrics"])
        assert check_thresholds(metrics, thresholds) == []
        assert report["gate_violations"] == []
        assert report["passed"] is True


def test_dataset_fixture_roundtrip() -> None:
    # The scoring helpers must accept the committed dataset's own shape.
    dataset = EvalDataset.model_validate(
        {"dataset_version": "1", "items": [answerable_item().model_dump()]}
    )
    assert dataset.items[0].gold_passages[0] == GoldPassage(
        document_id=GOLD_KEY, passage=GOLD_PASSAGE
    )


# --- Langfuse adapters against scripted stand-ins -----------------------------


async def test_trace_reader_polls_until_the_trace_exposes_retrieval() -> None:
    calls = 0
    doc_id = str(uuid4())

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(404)  # ingestion lag: not visible yet
        return httpx.Response(200, json={"output": {"retrieved_document_ids": [doc_id]}})

    reader = LangfuseTraceReader(
        "http://langfuse.test",
        "pk",
        "sk",
        timeout_s=5.0,
        poll_s=0.0,
        transport=httpx.MockTransport(handler),
    )
    output = await reader.trace_output("t" * 32)
    assert output["retrieved_document_ids"] == [doc_id]
    assert calls == 2
    await reader.aclose()


async def test_trace_reader_fails_loud_on_timeout() -> None:
    reader = LangfuseTraceReader(
        "http://langfuse.test",
        "pk",
        "sk",
        timeout_s=0.05,
        poll_s=0.01,
        transport=httpx.MockTransport(lambda request: httpx.Response(404)),
    )
    with pytest.raises(EvalRunError, match="never exposed"):
        await reader.trace_output("t" * 32)
    await reader.aclose()


class _StubScoreClient:
    def __init__(self, parent: "StubLangfuse") -> None:
        self._parent = parent

    def create(self, *, request: Any) -> Any:
        self._parent.run_scores.append(request)
        return SimpleNamespace(id="score-1")


class StubLangfuse:
    """Scripted stand-in for the Langfuse client slice the recorder uses —
    the same pattern as ScriptedLLM for the provider seam."""

    def __init__(self, *, dataset_exists: bool = False) -> None:
        self.api = SimpleNamespace(dataset_run_items=self, score=_StubScoreClient(self))
        self.run_items: list[Any] = []
        self.run_scores: list[Any] = []
        self.scores: list[dict[str, Any]] = []
        self.created_datasets: list[str] = []
        self.created_items: list[str] = []
        self.items: dict[str, Any] = {}
        self._dataset_exists = dataset_exists

    def create(self, *, request: Any) -> Any:
        self.run_items.append(request)
        return SimpleNamespace(id=f"ri-{len(self.run_items)}")

    def create_dataset(self, *, name: str, description: Any = None, metadata: Any = None) -> Any:
        self.created_datasets.append(name)
        self._dataset_exists = True
        return SimpleNamespace(id="ds-1")

    def get_dataset(self, name: str) -> Any:
        if not self._dataset_exists:
            raise NotFoundError(None)
        return SimpleNamespace(items=[SimpleNamespace(id=i) for i in self.items])

    def create_dataset_item(self, *, dataset_name: str, id: str, **kwargs: Any) -> Any:
        self.items[id] = kwargs
        self.created_items.append(id)
        return SimpleNamespace(id=id)

    def create_score(self, **kwargs: Any) -> None:
        self.scores.append(kwargs)

    def get_dataset_run(self, *, dataset_name: str, run_name: str) -> Any:
        return SimpleNamespace(id="run-42")


def make_score(**overrides: Any) -> ItemScore:
    base: dict[str, Any] = {
        "item_id": "ans-buyback",
        "type": "answerable",
        "caller": "member-a",
        "trace_id": "t" * 32,
        "abstained": False,
        "abstention_correct": True,
        "retrieval_hit": True,
        "citation_accuracy": 1.0,
        "citation_count": 1,
        "leaked": False,
        "leaked_documents": [],
    }
    base.update(overrides)
    return ItemScore(**base)


def make_report(scores: list[ItemScore]) -> RunReport:
    metrics = aggregate(scores)
    return RunReport(
        run_name="run-1",
        git_sha="a" * 40,
        git_dirty=False,
        config={"prompt_version": "1"},
        config_hash="b" * 64,
        dataset_version="1",
        dataset_sha256="c" * 64,
        manifest_sha256="d" * 64,
        top_k=8,
        started_at="2026-11-27T00:00:00+00:00",
        duration_s=1.0,
        metrics=metrics,
        gate_violations=[],
        threshold_violations=[],
        passed=True,
        items=scores,
    )


async def test_recorder_creates_dataset_and_items_idempotently() -> None:
    stub = StubLangfuse()
    dataset = EvalDataset(
        dataset_version="1", items=[answerable_item(), answerable_item(id="ans-second")]
    )
    recorder = LangfuseRunRecorder(
        stub,
        dataset_name="rag-dd-eval",
        run_name="run-1",
        run_metadata={"git_sha": "a" * 40},
        run_description="baseline",
    )
    await recorder.start(dataset)
    assert stub.created_datasets == ["rag-dd-eval"]
    assert stub.created_items == ["ans-buyback", "ans-second"]
    # A second run reuses the same immutable items — no duplicates.
    await recorder.start(dataset)
    assert stub.created_datasets == ["rag-dd-eval"]
    assert stub.created_items == ["ans-buyback", "ans-second"]


async def test_recorder_links_the_app_trace_and_posts_item_scores() -> None:
    stub = StubLangfuse(dataset_exists=True)
    recorder = LangfuseRunRecorder(
        stub,
        dataset_name="rag-dd-eval",
        run_name="run-1",
        run_metadata={"git_sha": "a" * 40, "config_hash": "b" * 64},
        run_description="baseline",
    )
    item = answerable_item()
    score = make_score()
    await recorder.record_item(item, score)
    assert len(stub.run_items) == 1
    linked = stub.run_items[0]
    assert linked.run_name == "run-1"
    assert linked.dataset_item_id == item.id
    assert linked.trace_id == score.trace_id  # the app's OWN query trace
    assert linked.metadata == {"git_sha": "a" * 40, "config_hash": "b" * 64}
    names = {s["name"] for s in stub.scores}
    assert names == {
        "abstention_correct",
        "abstained",
        "acl_leak",
        "retrieval_hit",
        "citation_accuracy",
    }
    assert all(s["trace_id"] == score.trace_id for s in stub.scores)


async def test_recorder_finalize_posts_run_level_metric_scores() -> None:
    stub = StubLangfuse(dataset_exists=True)
    recorder = LangfuseRunRecorder(
        stub,
        dataset_name="rag-dd-eval",
        run_name="run-1",
        run_metadata={},
        run_description="baseline",
    )
    report = make_report([make_score()])
    await recorder.finalize(report)
    # Run-level scores go through the SYNCHRONOUS score API (confirmed
    # writes for trace-less scores), linked to the dataset run.
    assert stub.run_scores
    assert not stub.scores
    assert all(s.dataset_run_id == "run-42" for s in stub.run_scores)
    assert {s.name for s in stub.run_scores} == {
        "retrieval_hit_rate",
        "citation_accuracy",
        "abstention_correctness",
        "acl_leak_rate",
        "abstention_rate",
    }
    assert all(s.metadata["git_sha"] == "a" * 40 for s in stub.run_scores)
    assert all(s.metadata["config_hash"] == "b" * 64 for s in stub.run_scores)


def test_item_score_payloads_track_abstention_without_gating_it() -> None:
    abstained_acl = make_score(
        type="acl_negative",
        abstained=True,
        retrieval_hit=None,
        citation_accuracy=None,
        citation_count=0,
    )
    payloads = item_score_payloads(abstained_acl)
    assert {p["name"] for p in payloads} == {"abstention_correct", "abstained", "acl_leak"}
    by_name = {p["name"]: p for p in payloads}
    assert by_name["abstained"]["value"] == 1.0
    assert by_name["abstention_correct"]["value"] == 1.0


def test_run_score_payloads_skip_none_metrics() -> None:
    report = make_report(
        [make_score(type="acl_negative", retrieval_hit=None, citation_accuracy=None)]
    )
    payloads = run_score_payloads(report)
    names = {p["name"] for p in payloads}
    assert "retrieval_hit_rate" not in names
    assert "citation_accuracy" not in names
    assert "acl_leak_rate" in names


# --- faithfulness (ticket 13): tracked, never gated ---------------------------


def test_aggregate_faithfulness_means_over_judged_items_only() -> None:
    scores = [
        make_score(faithfulness=1.0),
        make_score(item_id="ans-2", faithfulness=0.5),
        # Abstained or judge-failed items carry no score and never drag the mean.
        make_score(item_id="ans-3", abstained=True, faithfulness=None),
        make_score(item_id="ans-4", faithfulness=None, judge_error="judge_unavailable"),
    ]
    metrics = aggregate(scores)
    assert metrics.faithfulness == 0.75
    assert metrics.judged_count == 2


def test_aggregate_faithfulness_is_none_when_nothing_was_judged() -> None:
    metrics = aggregate([make_score(abstained=True, faithfulness=None)])
    assert metrics.faithfulness is None
    assert metrics.judged_count == 0


def test_item_score_payloads_post_faithfulness_only_when_judged() -> None:
    judged = item_score_payloads(make_score(faithfulness=0.5))
    by_name = {p["name"]: p for p in judged}
    assert by_name["faithfulness"] == {
        "name": "faithfulness",
        "value": 0.5,
        "data_type": "NUMERIC",
    }
    unjudged = item_score_payloads(make_score(faithfulness=None))
    assert "faithfulness" not in {p["name"] for p in unjudged}


def test_run_score_payloads_post_faithfulness_when_present() -> None:
    report = make_report([make_score(faithfulness=0.75)])
    by_name = {p["name"]: p for p in run_score_payloads(report)}
    assert by_name["faithfulness"]["value"] == 0.75
    unjudged = make_report([make_score(abstained=True, faithfulness=None)])
    assert "faithfulness" not in {p["name"] for p in run_score_payloads(unjudged)}


def test_faithfulness_is_never_a_threshold_key() -> None:
    metrics = aggregate([make_score(faithfulness=0.0)])
    with pytest.raises(ValueError, match="unknown threshold key"):
        check_thresholds(metrics, {"faithfulness_min": 0.5})


async def test_build_judge_stack_fake_mode_uses_the_deterministic_judge() -> None:
    stack = build_judge_stack(Settings(provider_mode="fake"))
    assert isinstance(stack.judge, FakeJudge)
    assert stack.judge_llm is None
    await stack.aclose()


async def test_build_judge_stack_ollama_mode_uses_the_real_judge() -> None:
    stack = build_judge_stack(Settings(provider_mode="ollama", judge_model="other-judge"))
    assert isinstance(stack.judge, OllamaJudge)
    assert stack.judge_llm is not None
    await stack.aclose()
