# 07 — Grounded answers: the full query contract

Spec of record: `specs/rag-dd-platform-v1.md` (FR-12–FR-16, amendments 3/4, AC-5).

**What to build:** POST /v1/query works end-to-end: authenticate → principals → tenant-scoped transaction → embed question → hybrid retrieval + RRF → optional rerank slot (off) → prompt of ONLY authorized numbered chunks with document title and page → structured generation → verification → response {answer, abstained, citations[{chunk_id, document_id, title, page_start, page_end, quote}], trace_id}. Structured output is enforced mechanically: Ollama JSON-schema format mode + Pydantic validation of answer text and claims (each claim: chunk_ids + short quote), one repair retry on validation failure, then abstain. The citation verifier rejects any chunk id outside the retrieved set and any quote not found in the cited chunk after collapsing whitespace on both sides (case-sensitive substring). Empty retrieval or zero surviving citations → abstained=true with a short explanation, never a guess. A deterministic fake LLM lands here so CI and the eval smoke run free. Expect an elevated abstention rate from a 7B model required to quote verbatim — that is correct behavior, and the rate gets tracked by the eval runner ticket.

**Blocked by:** 06 — Retrieval with ACL + RRF.

**Status:** ready-for-agent

- [ ] Member asks a fixture question and receives an answer with verified citations (title, pages, quote)
- [ ] Fabricated chunk id and altered quote are rejected by the verifier (unit tests, AC-5)
- [ ] Quote matching collapses whitespace on both sides, case-sensitive substring
- [ ] Unanswerable question and empty retrieval produce abstained=true with explanation, not a guessed answer
- [ ] JSON-schema mode + Pydantic validation; one repair retry then abstain on persistent invalid output
- [ ] Prompt contains only authorized numbered chunks; outsider question over restricted-only content abstains
- [ ] Deterministic fake LLM enables offline API tests and CI eval smoke
- [ ] document_ids narrowing behavior holds through the full query path
- [ ] Coverage gate ratcheted per the plan