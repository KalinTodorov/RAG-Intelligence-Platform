"""Ticket 13: the faithfulness judge and its calibration (seam 3, pure).

The judge decomposes an answer into atomic claims and verdicts each against
the retrieved context; faithfulness is the supported fraction. A 7B judging
its own output is noisy and self-lenient, so the judge is calibrated against
user-approved human labels and the agreement is a first-class artifact.
Judge failures degrade scores gracefully — they never crash a run. The
API-seam integration lives in test_eval_runner.py.
"""

import json

from app.evaljudge import (
    JUDGE_PROMPT_VERSION,
    JUDGE_SCHEMA,
    CalibrationClaim,
    CalibrationItem,
    CalibrationSample,
    FakeJudge,
    JudgeVerdict,
    OllamaJudge,
    agreement,
    build_judge_prompt,
    faithfulness_score,
    parse_judge_verdict,
    validate_calibration,
)
from tests.conftest import BrokenLLM, ScriptedLLM

QUESTION = "How much stock did Apple repurchase in fiscal 2024?"
ANSWER = "Apple repurchased $95.0 billion of its common stock during 2024."
CONTEXT = ["Apple repurchased $95.0 billion of its common stock during 2024."]


def test_faithfulness_is_the_supported_claim_fraction() -> None:
    verdict = JudgeVerdict.model_validate(
        {
            "claims": [
                {"claim": "Apple repurchased $95.0 billion in 2024.", "supported": True},
                {"claim": "The buyback was the largest ever.", "supported": False},
                {"claim": "The program was authorized in May 2024.", "supported": True},
            ]
        }
    )
    assert faithfulness_score(verdict) == 2 / 3


def test_verdict_with_no_claims_has_no_faithfulness() -> None:
    assert faithfulness_score(JudgeVerdict(claims=[])) is None


def test_rubric_prompt_is_strict_and_carries_question_answer_and_numbered_context() -> None:
    prompt = build_judge_prompt(
        "How much stock did Apple repurchase in fiscal 2024?",
        "Apple repurchased $95.0 billion of its common stock during 2024, the largest ever.",
        ["Apple repurchased $95.0 billion of its common stock during 2024.", "Other text."],
    )
    assert "How much stock did Apple repurchase in fiscal 2024?" in prompt
    assert "the largest ever" in prompt
    assert "[1] Apple repurchased $95.0 billion" in prompt
    assert "[2] Other text." in prompt
    # Strict rubric: outside knowledge and partial support never count.
    assert "ONLY" in prompt
    assert "outside knowledge" in prompt.lower()
    assert "unsupported" in prompt.lower()
    assert JUDGE_PROMPT_VERSION == "1"


def test_parse_judge_verdict_accepts_valid_json_and_rejects_garbage() -> None:
    raw = json.dumps({"claims": [{"claim": "Revenue grew 12%.", "supported": True}]})
    verdict = parse_judge_verdict(raw)
    assert verdict is not None
    assert faithfulness_score(verdict) == 1.0
    assert parse_judge_verdict("not json") is None
    assert parse_judge_verdict(json.dumps({"claims": [{"claim": "", "supported": True}]})) is None
    assert parse_judge_verdict(json.dumps({"claims": [{"claim": "x"}]})) is None


# --- the judge adapter (scripted LLM stand-in, same pattern as providers) ----


async def test_judge_scores_a_valid_verdict_through_the_schema_seam() -> None:
    llm = ScriptedLLM(
        [
            json.dumps(
                {
                    "claims": [
                        {"claim": "Apple repurchased $95.0 billion in 2024.", "supported": True},
                        {"claim": "It was the largest buyback ever.", "supported": False},
                    ]
                }
            )
        ]
    )
    result = await OllamaJudge(llm).judge(QUESTION, ANSWER, CONTEXT)
    assert result.score == 0.5
    assert result.error is None
    assert [c.supported for c in result.claims] == [True, False]
    assert llm.calls == 1
    assert llm.schemas == [JUDGE_SCHEMA]
    assert ANSWER in llm.prompts[0]


async def test_judge_repairs_once_on_invalid_output() -> None:
    llm = ScriptedLLM(["garbage", json.dumps({"claims": [{"claim": "x", "supported": True}]})])
    result = await OllamaJudge(llm).judge(QUESTION, ANSWER, CONTEXT)
    assert result.score == 1.0
    assert result.error is None
    assert llm.calls == 2
    assert "valid JSON" in llm.prompts[1]


async def test_judge_invalid_output_degrades_gracefully_never_raises() -> None:
    llm = ScriptedLLM(["garbage", "still garbage"])
    result = await OllamaJudge(llm).judge(QUESTION, ANSWER, CONTEXT)
    assert result.score is None
    assert result.claims == []
    assert result.error == "judge_invalid_output"
    assert llm.calls == 2  # one repair retry, then give up quietly


async def test_judge_transport_failure_degrades_gracefully_never_raises() -> None:
    result = await OllamaJudge(BrokenLLM()).judge(QUESTION, ANSWER, CONTEXT)
    assert result.score is None
    assert result.error == "judge_unavailable"


async def test_judge_empty_claims_is_a_valid_verdict_without_a_score() -> None:
    llm = ScriptedLLM([json.dumps({"claims": []})])
    result = await OllamaJudge(llm).judge(QUESTION, ANSWER, CONTEXT)
    assert result.score is None
    assert result.error is None


async def test_fake_judge_is_deterministic_keyword_grounding() -> None:
    judge = FakeJudge()
    answer = (
        "Apple repurchased $95.0 billion of its common stock during 2024. "
        "The board authorized additional purchases."
    )
    result = await judge.judge(QUESTION, answer, CONTEXT)
    assert result.error is None
    assert result.score == 0.5
    assert [c.supported for c in result.claims] == [True, False]
    assert await judge.judge(QUESTION, answer, CONTEXT) == result


async def test_fake_judge_empty_answer_has_no_claims() -> None:
    result = await FakeJudge().judge(QUESTION, "", CONTEXT)
    assert result.score is None
    assert result.claims == []
    assert result.error is None


# --- calibration: judge-human agreement (hand-computed expectations) ---------


def calibration_item(item_id: str, verdicts: list[tuple[bool, bool]]) -> CalibrationItem:
    return CalibrationItem(
        item_id=item_id,
        question=QUESTION,
        answer=ANSWER,
        context=CONTEXT,
        claims=[
            CalibrationClaim(claim=f"claim {i}", judge_supported=judge, human_supported=human)
            for i, (judge, human) in enumerate(verdicts)
        ],
    )


def calibration_sample(items: list[CalibrationItem]) -> CalibrationSample:
    return CalibrationSample(
        calibration_version="1",
        judge_model="qwen2.5:7b-instruct",
        judge_prompt_version="1",
        source_run="run-1",
        dataset_sha256="e" * 64,
        items=items,
    )


def test_agreement_counts_claim_matches_and_score_distance() -> None:
    # item 1: judge 0.5, human 0.5 (exact); item 2: judge 1.0, human 0.0.
    sample = calibration_sample(
        [
            calibration_item("i-1", [(True, True), (False, False)]),
            calibration_item("i-2", [(True, False)]),
        ]
    )
    report = agreement(sample)
    assert report.item_count == 2
    assert report.claim_count == 3
    assert report.claim_agreement == 2 / 3
    assert report.exact_item_match_rate == 0.5
    assert report.mean_abs_score_diff == 0.5
    # Positive bias = the judge is self-lenient relative to the human.
    assert report.mean_score_bias == 0.5


def test_perfect_agreement_is_one_with_zero_distance_and_bias() -> None:
    sample = calibration_sample([calibration_item("i-1", [(True, True), (False, False)])])
    report = agreement(sample)
    assert report.claim_agreement == 1.0
    assert report.exact_item_match_rate == 1.0
    assert report.mean_abs_score_diff == 0.0
    assert report.mean_score_bias == 0.0


def test_item_scores_are_the_supported_fractions_of_each_label_set() -> None:
    item = calibration_item("i-1", [(True, False), (True, True), (False, True)])
    assert item.judge_score == 2 / 3
    assert item.human_score == 2 / 3


def test_calibration_validation_requires_roughly_twenty_unique_items() -> None:
    small = calibration_sample([calibration_item("i-1", [(True, True)])])
    problems = validate_calibration(small)
    assert any("item count" in p for p in problems)
    twenty = calibration_sample([calibration_item(f"i-{n}", [(True, True)]) for n in range(20)])
    assert validate_calibration(twenty) == []
    duplicated = calibration_sample([calibration_item("i-1", [(True, True)]) for _ in range(20)])
    assert any("duplicate" in p for p in validate_calibration(duplicated))
