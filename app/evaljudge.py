"""Faithfulness judge and calibration (ticket 13).

The local 7B judges its own pipeline's output, which is noisy and
self-lenient — so the judge is calibrated against user-approved human
labels and the judge-human agreement is a first-class artifact that bounds
how much the faithfulness scores can be trusted.

Faithfulness = the fraction of the answer's atomic claims supported by the
retrieved context (0-1). Abstained items have no answer claims and are never
judged. Judge failures (transport, invalid output) degrade the item's score
to None with a recorded error — they never crash a run.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field, ValidationError

from app.providers import LLM, LLMError, content_keywords

# Bump when the rubric changes: eval runs fingerprint it into the config
# hash so runs across judge revisions stay comparable (same rule as the
# generation prompt version).
JUDGE_PROMPT_VERSION = "1"

JUDGE_RUBRIC = (
    "You are a STRICT faithfulness judge for a due-diligence Q&A system. "
    "Decompose the ANSWER into atomic factual claims and verdict each one "
    "against ONLY the numbered CONTEXT passages below.\n"
    "Rules:\n"
    "- A claim is supported ONLY if the context explicitly states it or directly "
    "entails it.\n"
    "- Partial support, exaggeration, contradiction, or outside knowledge means "
    "unsupported.\n"
    "- Do not use outside knowledge. Do not give the answer the benefit of the doubt.\n"
    "- Judge factual content only, not style or wording.\n"
    '- Reply with JSON only: {"claims": [{"claim": string, "supported": boolean}]}'
)


def build_judge_prompt(question: str, answer: str, passages: Sequence[str]) -> str:
    parts = [
        JUDGE_RUBRIC,
        "",
        f"Question: {' '.join(question.split())}",
        "",
        f"Answer: {' '.join(answer.split())}",
        "",
        "Context:",
    ]
    for number, passage in enumerate(passages, start=1):
        parts.append("")
        parts.append(f"[{number}] {passage}")
    return "\n".join(parts)


class JudgeClaim(BaseModel):
    """One atomic answer claim with the judge's support verdict."""

    claim: str = Field(min_length=1)
    supported: bool


class JudgeVerdict(BaseModel):
    claims: list[JudgeClaim]


JUDGE_SCHEMA = JudgeVerdict.model_json_schema()


def parse_judge_verdict(raw: str) -> JudgeVerdict | None:
    try:
        return JudgeVerdict.model_validate_json(raw)
    except ValidationError:
        return None


def faithfulness_score(verdict: JudgeVerdict) -> float | None:
    """Supported fraction; no claims -> no score (nothing to judge)."""
    if not verdict.claims:
        return None
    return sum(claim.supported for claim in verdict.claims) / len(verdict.claims)


@dataclass(frozen=True)
class JudgeResult:
    """One item's judge outcome. A failure is a None score plus an error
    tag — never an exception: the run degrades gracefully and continues."""

    score: float | None
    claims: list[JudgeClaim]
    error: str | None = None


class Judge(Protocol):
    async def judge(self, question: str, answer: str, passages: Sequence[str]) -> JudgeResult: ...


JUDGE_REPAIR_INSTRUCTION = (
    "Your previous reply was not valid JSON for the required schema. "
    "Reply again with ONLY valid JSON."
)


class OllamaJudge:
    """The local 7B as judge, through the same LLM seam as generation (the
    live script injects an OllamaProvider bound to the judge model). ONE
    repair retry on invalid output — mirroring structured_generation — then
    a graceful None. Transport failures are graceful too: a judge outage
    degrades faithfulness scores, it never fails the run."""

    def __init__(self, llm: LLM) -> None:
        self._llm = llm

    async def judge(self, question: str, answer: str, passages: Sequence[str]) -> JudgeResult:
        prompt = build_judge_prompt(question, answer, passages)
        request = prompt
        for _ in range(2):
            try:
                raw = await self._llm.generate(request, JUDGE_SCHEMA)
            except LLMError:
                return JudgeResult(score=None, claims=[], error="judge_unavailable")
            verdict = parse_judge_verdict(raw)
            if verdict is not None:
                return JudgeResult(score=faithfulness_score(verdict), claims=verdict.claims)
            request = f"{prompt}\n\n{JUDGE_REPAIR_INSTRUCTION}"
        return JudgeResult(score=None, claims=[], error="judge_invalid_output")


class FakeJudge:
    """Deterministic offline judge for tests/CI/eval smoke (no GPU).

    One claim per answer sentence (same sentence split as FakeLLM); a
    sentence is supported iff EVERY content keyword appears in the context.
    Deliberately not semantically smart — reproducible, like the provider
    fakes it stands in for.
    """

    async def judge(self, question: str, answer: str, passages: Sequence[str]) -> JudgeResult:
        context_keywords = content_keywords(" ".join(passages))
        claims = [
            JudgeClaim(claim=sentence, supported=content_keywords(sentence) <= context_keywords)
            for sentence in (part.strip() for part in re.split(r"(?<=[.!?])\s+", answer.strip()))
            if sentence
        ]
        verdict = JudgeVerdict(claims=claims)
        return JudgeResult(score=faithfulness_score(verdict), claims=claims)


# --- calibration against human labels (human-gated artifact) -----------------


class CalibrationClaim(BaseModel):
    """One judge-decomposed claim adjudicated by both judge and human. The
    claim decomposition is the judge's; the human flips support verdicts.
    This bounds judge noise on the SUPPORT decision — the part that makes
    faithfulness trustworthy or not."""

    claim: str = Field(min_length=1)
    judge_supported: bool
    human_supported: bool


class CalibrationItem(BaseModel):
    item_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    context: list[str] = Field(min_length=1)
    claims: list[CalibrationClaim] = Field(min_length=1)

    @property
    def judge_score(self) -> float:
        return sum(c.judge_supported for c in self.claims) / len(self.claims)

    @property
    def human_score(self) -> float:
        return sum(c.human_supported for c in self.claims) / len(self.claims)


class CalibrationSample(BaseModel):
    calibration_version: str
    judge_model: str
    judge_prompt_version: str
    source_run: str
    dataset_sha256: str
    items: list[CalibrationItem]


def validate_calibration(sample: CalibrationSample) -> list[str]:
    """~20 items (15-25 admissible), unique ids — the ticket's sample size."""
    problems: list[str] = []
    if not 15 <= len(sample.items) <= 25:
        problems.append(f"item count {len(sample.items)} outside 15-25")
    seen: set[str] = set()
    for item in sample.items:
        if item.item_id in seen:
            problems.append(f"duplicate item id: {item.item_id}")
        seen.add(item.item_id)
    return problems


@dataclass(frozen=True)
class AgreementReport:
    item_count: int
    claim_count: int
    claim_agreement: float
    exact_item_match_rate: float
    mean_abs_score_diff: float
    # judge - human: positive means the judge is self-lenient.
    mean_score_bias: float


def agreement(sample: CalibrationSample) -> AgreementReport:
    claims = [claim for item in sample.items for claim in item.claims]
    diffs = [item.judge_score - item.human_score for item in sample.items]
    return AgreementReport(
        item_count=len(sample.items),
        claim_count=len(claims),
        claim_agreement=sum(c.judge_supported == c.human_supported for c in claims) / len(claims),
        exact_item_match_rate=sum(diff == 0 for diff in diffs) / len(diffs),
        mean_abs_score_diff=sum(abs(diff) for diff in diffs) / len(diffs),
        mean_score_bias=sum(diffs) / len(diffs),
    )
