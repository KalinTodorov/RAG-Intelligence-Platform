"""Generation domain: prompt builder, structured output, citation verifier.

The verifier is spec access-control layer 5 and the grounding gate (AC-5):
a cited chunk id must be in the retrieved set, and the quote must appear in
that chunk's text after collapsing whitespace on BOTH sides — case-sensitive
substring. Failures are dropped; zero surviving citations means abstention,
never a guessed answer.
"""

import json
from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from app.providers import LLM
from app.retrieval import RetrievedChunk


class Claim(BaseModel):
    """One model claim: the chunk(s) it rests on plus a short verbatim quote."""

    chunk_ids: list[UUID] = Field(min_length=1)
    quote: str = Field(min_length=1)


class GeneratedAnswer(BaseModel):
    answer: str = Field(min_length=1)
    claims: list[Claim]


# Handed to Ollama's JSON-schema format mode so the shape is enforced
# mechanically; Pydantic still validates semantics (non-empty fields, UUIDs).
ANSWER_SCHEMA = GeneratedAnswer.model_json_schema()


class Citation(BaseModel):
    chunk_id: UUID
    document_id: UUID
    title: str
    page_start: int | None
    page_end: int | None
    quote: str


def collapse_whitespace(text: str) -> str:
    return " ".join(text.split())


# Bump when PROMPT_RULES or the source format changes: eval runs fingerprint
# it into the config hash so runs across prompt revisions stay comparable.
PROMPT_VERSION = "1"

PROMPT_RULES = (
    "You are a due-diligence assistant. Answer the question using ONLY the numbered "
    "sources below.\n"
    "Rules:\n"
    "- Ground every claim in the sources: cite the chunk_id(s) it comes from and copy a "
    "short VERBATIM quote exactly from the cited source text.\n"
    "- Do not use outside knowledge. If the sources do not cover the question, return an "
    "empty claims list and a one-sentence explanation as the answer.\n"
    '- Reply with JSON only: {"answer": string, "claims": [{"chunk_ids": [string], '
    '"quote": string}]}'
)


def build_prompt(question: str, chunks: Sequence[RetrievedChunk]) -> str:
    """Numbered authorized chunks with id, title, pages, section, and text.

    Only the chunks handed in (already ACL-filtered by retrieval) appear —
    spec access-control layer 4. The question is whitespace-collapsed to one
    line; the format is shared with FakeLLM's parser.
    """
    parts = [PROMPT_RULES, "", f"Question: {collapse_whitespace(question)}", "", "Sources:"]
    for number, chunk in enumerate(chunks, start=1):
        pages = (
            f"{chunk.page_start}-{chunk.page_end}"
            if chunk.page_start is not None and chunk.page_end is not None
            else "n/a"
        )
        parts.append("")
        parts.append(
            f"[{number}] chunk_id={chunk.chunk_id} | title={chunk.title} | "
            f"pages={pages} | section={chunk.section or '-'}"
        )
        parts.append(chunk.text)
    return "\n".join(parts)


REPAIR_INSTRUCTION = (
    "Your previous reply was invalid for the required JSON schema. "
    "Validation errors: {feedback}. Reply again with ONLY valid JSON."
)


async def structured_generation(llm: LLM, prompt: str) -> GeneratedAnswer | None:
    """Generate and validate; ONE repair retry on invalid output, then None
    (the caller abstains). Transport errors (LLMError) propagate — they are a
    503, not an abstention. Feedback carries field names and messages only,
    never model or document text."""
    request = prompt
    for _ in range(2):
        raw = await llm.generate(request, ANSWER_SCHEMA)
        try:
            return GeneratedAnswer.model_validate_json(raw)
        except ValidationError as exc:
            feedback = json.dumps(
                exc.errors(include_url=False, include_context=False, include_input=False)
            )
            request = f"{prompt}\n\n{REPAIR_INSTRUCTION.format(feedback=feedback)}"
    return None


def verify_citations(claims: Sequence[Claim], chunks: Sequence[RetrievedChunk]) -> list[Citation]:
    """Verified citations in claim order; fabricated ids and altered quotes
    are dropped. A quote that collapses to empty never verifies."""
    by_id = {chunk.chunk_id: chunk for chunk in chunks}
    citations: list[Citation] = []
    seen: set[tuple[UUID, str]] = set()
    for claim in claims:
        quote = collapse_whitespace(claim.quote)
        if not quote:
            continue
        for chunk_id in claim.chunk_ids:
            chunk = by_id.get(chunk_id)
            if chunk is None or quote not in collapse_whitespace(chunk.text):
                continue
            # Dedup on the collapsed quote — the same passage quoted with
            # different whitespace is one citation, matching the match rule.
            key = (chunk_id, quote)
            if key in seen:
                continue
            seen.add(key)
            citations.append(
                Citation(
                    chunk_id=chunk.chunk_id,
                    document_id=chunk.document_id,
                    title=chunk.title,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    quote=claim.quote,
                )
            )
    return citations
