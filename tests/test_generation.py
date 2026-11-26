"""Seam 3: pure generation domain — citation verifier, prompt builder,
structured-output validation with one repair retry. No I/O.

Verifier expectations are hand-worked from the spec rule (amendment 3):
chunk id must be in the retrieved set; quote must be a case-sensitive
substring of the cited chunk after collapsing whitespace on BOTH sides.
"""

import json
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.generation import (
    Claim,
    GeneratedAnswer,
    build_prompt,
    collapse_whitespace,
    structured_generation,
    verify_citations,
)
from app.providers import LLMError
from app.retrieval import RetrievedChunk
from tests.conftest import BrokenLLM, ScriptedLLM

CHUNK_A_ID = uuid4()
CHUNK_B_ID = uuid4()
DOC_A_ID = uuid4()
DOC_B_ID = uuid4()

CHUNK_A = RetrievedChunk(
    chunk_id=CHUNK_A_ID,
    document_id=DOC_A_ID,
    title="Alpha 10-K",
    text="Revenue  grew\n to twelve billion dollars in fiscal 2024.",
    section="Item 7",
    page_start=1,
    page_end=2,
)
CHUNK_B = RetrievedChunk(
    chunk_id=CHUNK_B_ID,
    document_id=DOC_B_ID,
    title="Confidential memo",
    text="The merger target valuation is nine billion dollars.",
    section=None,
    page_start=3,
    page_end=3,
)


def test_collapse_whitespace_runs_and_newlines_become_single_spaces() -> None:
    assert collapse_whitespace("  Revenue\t grew\n\n to  twelve billion. \n") == (
        "Revenue grew to twelve billion."
    )
    assert collapse_whitespace("") == ""


def test_valid_claim_yields_citation_with_title_pages_and_verbatim_quote() -> None:
    claims = [Claim(chunk_ids=[CHUNK_A_ID], quote="twelve billion dollars")]
    citations = verify_citations(claims, [CHUNK_A, CHUNK_B])
    assert len(citations) == 1
    citation = citations[0]
    assert citation.chunk_id == CHUNK_A_ID
    assert citation.document_id == DOC_A_ID
    assert citation.title == "Alpha 10-K"
    assert (citation.page_start, citation.page_end) == (1, 2)
    assert citation.quote == "twelve billion dollars"


def test_fabricated_chunk_id_is_rejected() -> None:
    claims = [Claim(chunk_ids=[uuid4()], quote="twelve billion dollars")]
    assert verify_citations(claims, [CHUNK_A, CHUNK_B]) == []


def test_altered_quote_is_rejected() -> None:
    # One word changed against the source text: not a verbatim quote.
    claims = [Claim(chunk_ids=[CHUNK_A_ID], quote="thirteen billion dollars")]
    assert verify_citations(claims, [CHUNK_A, CHUNK_B]) == []


def test_quote_matching_is_case_sensitive() -> None:
    claims = [Claim(chunk_ids=[CHUNK_A_ID], quote="TWELVE BILLION DOLLARS")]
    assert verify_citations(claims, [CHUNK_A, CHUNK_B]) == []


def test_quote_matching_collapses_whitespace_on_both_sides() -> None:
    # Chunk text has a double space and a newline; the quote is single-spaced.
    claims = [Claim(chunk_ids=[CHUNK_A_ID], quote="Revenue grew to twelve billion dollars")]
    citations = verify_citations(claims, [CHUNK_A])
    assert len(citations) == 1
    # The model's original quote is returned, not the normalized form.
    assert citations[0].quote == "Revenue grew to twelve billion dollars"


def test_whitespace_only_quote_is_rejected() -> None:
    # "" is a substring of everything after collapsing — it must not verify.
    claims = [Claim(chunk_ids=[CHUNK_A_ID], quote="   \n\t ")]
    assert verify_citations(claims, [CHUNK_A]) == []


def test_mixed_claim_keeps_only_verifiable_pairs() -> None:
    claims = [Claim(chunk_ids=[uuid4(), CHUNK_A_ID], quote="twelve billion dollars")]
    citations = verify_citations(claims, [CHUNK_A, CHUNK_B])
    assert [c.chunk_id for c in citations] == [CHUNK_A_ID]


def test_multi_chunk_claim_verifies_each_cited_chunk_independently() -> None:
    # The quote exists in A but not in B: only A survives.
    claims = [Claim(chunk_ids=[CHUNK_A_ID, CHUNK_B_ID], quote="twelve billion dollars")]
    citations = verify_citations(claims, [CHUNK_A, CHUNK_B])
    assert [c.chunk_id for c in citations] == [CHUNK_A_ID]


def test_duplicate_chunk_quote_pairs_are_deduplicated() -> None:
    claims = [
        Claim(chunk_ids=[CHUNK_A_ID], quote="twelve billion dollars"),
        Claim(chunk_ids=[CHUNK_A_ID], quote="twelve billion dollars"),
    ]
    assert len(verify_citations(claims, [CHUNK_A])) == 1


def test_whitespace_variant_quotes_deduplicate_to_one_citation() -> None:
    # Matching is on collapsed whitespace, so dedup must be too: these two
    # quotes are the same passage and must not yield duplicate citations.
    claims = [
        Claim(chunk_ids=[CHUNK_A_ID], quote="twelve  billion dollars"),
        Claim(chunk_ids=[CHUNK_A_ID], quote="twelve billion dollars"),
    ]
    assert len(verify_citations(claims, [CHUNK_A])) == 1


def test_empty_claims_yield_no_citations() -> None:
    assert verify_citations([], [CHUNK_A, CHUNK_B]) == []


def test_citation_order_follows_claim_then_chunk_id_order() -> None:
    claims = [
        Claim(chunk_ids=[CHUNK_B_ID], quote="nine billion dollars"),
        Claim(chunk_ids=[CHUNK_A_ID], quote="twelve billion dollars"),
    ]
    citations = verify_citations(claims, [CHUNK_A, CHUNK_B])
    assert [c.chunk_id for c in citations] == [CHUNK_B_ID, CHUNK_A_ID]


def test_retrieved_chunk_without_pages_yields_null_pages() -> None:
    chunk = RetrievedChunk(
        chunk_id=CHUNK_A_ID,
        document_id=DOC_A_ID,
        title="Notes",
        text="twelve billion dollars",
        section=None,
        page_start=None,
        page_end=None,
    )
    citations = verify_citations(
        [Claim(chunk_ids=[CHUNK_A_ID], quote="twelve billion dollars")], [chunk]
    )
    assert (citations[0].page_start, citations[0].page_end) == (None, None)


def test_uuid_claim_ids_accept_string_form() -> None:
    # The LLM emits JSON strings; Pydantic coerces them to UUIDs.
    claim = Claim.model_validate({"chunk_ids": [str(CHUNK_A_ID)], "quote": "twelve billion"})
    assert claim.chunk_ids == [CHUNK_A_ID]
    assert isinstance(claim.chunk_ids[0], UUID)


# --- prompt builder ---------------------------------------------------------


def test_prompt_numbers_authorized_chunks_with_id_title_pages_and_text() -> None:
    prompt = build_prompt("What was fiscal 2024 revenue?", [CHUNK_A, CHUNK_B])
    assert "What was fiscal 2024 revenue?" in prompt
    assert f"[1] chunk_id={CHUNK_A_ID}" in prompt
    assert f"[2] chunk_id={CHUNK_B_ID}" in prompt
    assert "Alpha 10-K" in prompt
    assert "Confidential memo" in prompt
    assert "1-2" in prompt  # page range
    assert "Item 7" in prompt  # section
    assert CHUNK_A.text in prompt
    assert CHUNK_B.text in prompt


def test_prompt_contains_only_the_given_chunks() -> None:
    prompt = build_prompt("question", [CHUNK_A])
    assert str(CHUNK_B_ID) not in prompt
    assert CHUNK_B.text not in prompt


def test_prompt_handles_missing_pages_and_section() -> None:
    chunk = RetrievedChunk(
        chunk_id=CHUNK_A_ID,
        document_id=DOC_A_ID,
        title="Notes",
        text="some text",
        section=None,
        page_start=None,
        page_end=None,
    )
    prompt = build_prompt("question", [chunk])
    assert f"chunk_id={CHUNK_A_ID}" in prompt
    assert "some text" in prompt


# --- structured generation with one repair retry ----------------------------


VALID_JSON = json.dumps(
    {
        "answer": "Revenue grew to twelve billion dollars.",
        "claims": [{"chunk_ids": [str(CHUNK_A_ID)], "quote": "twelve billion dollars"}],
    }
)


async def test_valid_first_output_parses_without_retry() -> None:
    llm = ScriptedLLM([VALID_JSON])
    result = await structured_generation(llm, "PROMPT")
    assert isinstance(result, GeneratedAnswer)
    assert result.claims[0].chunk_ids == [CHUNK_A_ID]
    assert llm.prompts == ["PROMPT"]
    # The JSON schema is handed to the provider (Ollama format mode).
    assert llm.schemas[0]["type"] == "object"
    assert "claims" in llm.schemas[0]["properties"]


async def test_invalid_json_gets_one_repair_retry_then_parses() -> None:
    llm = ScriptedLLM(["this is not json", VALID_JSON])
    result = await structured_generation(llm, "PROMPT")
    assert isinstance(result, GeneratedAnswer)
    assert len(llm.prompts) == 2
    # The repair call carries the original prompt plus validation feedback.
    assert llm.prompts[1].startswith("PROMPT")
    assert llm.prompts[1] != llm.prompts[0]


@pytest.mark.parametrize(
    "bad",
    [
        json.dumps({"answer": "", "claims": []}),  # empty answer text
        json.dumps({"answer": "x", "claims": [{"chunk_ids": [], "quote": "q"}]}),
        json.dumps({"answer": "x", "claims": [{"chunk_ids": [str(CHUNK_A_ID)]}]}),
        json.dumps({"answer": "x", "claims": [{"chunk_ids": ["not-a-uuid"], "quote": "q"}]}),
        json.dumps({"claims": []}),  # missing answer
    ],
)
async def test_pydantic_invalid_output_triggers_repair(bad: str) -> None:
    llm = ScriptedLLM([bad, VALID_JSON])
    result = await structured_generation(llm, "PROMPT")
    assert isinstance(result, GeneratedAnswer)
    assert len(llm.prompts) == 2


async def test_persistent_invalid_output_abstains_after_exactly_one_retry() -> None:
    llm = ScriptedLLM(["garbage", "still garbage"])
    result = await structured_generation(llm, "PROMPT")
    assert result is None
    assert len(llm.prompts) == 2  # initial + one repair, never a third


async def test_empty_claims_is_valid_output_abstention_is_decided_downstream() -> None:
    llm = ScriptedLLM([json.dumps({"answer": "The sources do not cover this.", "claims": []})])
    result = await structured_generation(llm, "PROMPT")
    assert isinstance(result, GeneratedAnswer)
    assert result.claims == []


async def test_llm_transport_error_propagates() -> None:
    with pytest.raises(LLMError):
        await structured_generation(BrokenLLM(), "PROMPT")


# --- property: the verifier is sound for ANY inputs --------------------------


@given(
    texts=st.lists(st.text(min_size=1, max_size=60), min_size=1, max_size=3, unique=True),
    pick=st.integers(min_value=0, max_value=5),
    quote_mode=st.sampled_from(["prefix", "foreign", "blank", "random"]),
    random_quote=st.text(max_size=30),
)
def test_verifier_never_returns_unauthorized_or_nonverbatim_citations(
    texts: list[str], pick: int, quote_mode: str, random_quote: str
) -> None:
    chunks = [
        RetrievedChunk(
            chunk_id=uuid4(),
            document_id=uuid4(),
            title="t",
            text=text,
            section=None,
            page_start=None,
            page_end=None,
        )
        for text in texts
    ]
    text_of = {chunk.chunk_id: chunk.text for chunk in chunks}
    # The claim may cite a real id or a fabricated one.
    all_ids = [*text_of, uuid4()]
    chosen = all_ids[pick % len(all_ids)]
    quote = {
        "prefix": text_of.get(chosen, "x")[:10],
        "foreign": "zzz-not-in-any-chunk",
        "blank": "   ",
        "random": random_quote,
    }[quote_mode]
    claims = [Claim(chunk_ids=[chosen], quote=quote)] if quote else []

    citations = verify_citations(claims, chunks)

    for citation in citations:
        assert citation.chunk_id in text_of  # never an id outside the retrieved set
        normalized = collapse_whitespace(citation.quote)
        assert normalized  # a blank quote never verifies
        assert normalized in collapse_whitespace(text_of[citation.chunk_id])
    assert len({(c.chunk_id, c.quote) for c in citations}) == len(citations)
