# 07 — Grounded answers: the full query contract

Spec of record: `specs/rag-dd-platform-v1.md` (FR-12–FR-16, amendments 3/4, AC-5).

**What to build:** POST /v1/query works end-to-end: authenticate → principals → tenant-scoped transaction → embed question → hybrid retrieval + RRF → optional rerank slot (off) → prompt of ONLY authorized numbered chunks with document title and page → structured generation → verification → response {answer, abstained, citations[{chunk_id, document_id, title, page_start, page_end, quote}], trace_id}. Structured output is enforced mechanically: Ollama JSON-schema format mode + Pydantic validation of answer text and claims (each claim: chunk_ids + short quote), one repair retry on validation failure, then abstain. The citation verifier rejects any chunk id outside the retrieved set and any quote not found in the cited chunk after collapsing whitespace on both sides (case-sensitive substring). Empty retrieval or zero surviving citations → abstained=true with a short explanation, never a guess. A deterministic fake LLM lands here so CI and the eval smoke run free. Expect an elevated abstention rate from a 7B model required to quote verbatim — that is correct behavior, and the rate gets tracked by the eval runner ticket.

**Blocked by:** 06 — Retrieval with ACL + RRF.

**Status:** done

- [x] Member asks a fixture question and receives an answer with verified citations (title, pages, quote) — `test_member_gets_answer_with_verified_citations` (synthetic fixture, pages 1–2) and `test_member_asks_a_question_over_the_committed_10k_fixture` (real AAPL 10-K, quote checked as raw substring of the cited chunk)
- [x] Fabricated chunk id and altered quote are rejected by the verifier (unit tests, AC-5) — `test_generation.py` unit + hypothesis soundness property; end-to-end rejection via scripted LLM in `test_query_api.py`
- [x] Quote matching collapses whitespace on both sides, case-sensitive substring — `test_quote_matching_collapses_whitespace_on_both_sides`, `test_quote_matching_is_case_sensitive`, blank-quote guard
- [x] Unanswerable question and empty retrieval produce abstained=true with explanation, not a guessed answer — empty-tenant test, xylophone question, outsider restricted-only test (no restricted text in the explanation)
- [x] JSON-schema mode + Pydantic validation; one repair retry then abstain on persistent invalid output — `OllamaLLM` sends `format=ANSWER_SCHEMA` (MockTransport test); repair-then-answer and exactly-two-attempts tests at seams 1 and 3
- [x] Prompt contains only authorized numbered chunks; outsider question over restricted-only content abstains — `test_prompt_contains_only_the_given_chunks`; outsider/insider pair test
- [x] Deterministic fake LLM enables offline API tests and CI eval smoke — extractive `FakeLLM` (verbatim sentence quotes, keyword-overlap abstention); `PROVIDER_MODE=fake` env switch; whole suite runs without Ollama
- [x] document_ids narrowing behavior holds through the full query path — parametrized narrowing cases incl. unauthorized and unknown ids
- [x] Coverage gate ratcheted per the plan — `fail_under` 75 → 78; full suite 261 passed at 98.54%

Implementation notes: `app/generation.py` (prompt builder, `GeneratedAnswer`/`Claim` models, repair loop, pure verifier), `app/query.py` (POST /v1/query), `OllamaProvider` (ONE HTTP client implementing both Embedder and LLM, per the locked spec decision) + `FakeLLM` + `Reranker` protocol / `IdentityReranker` slot in `app/providers.py` (`RERANK_ENABLED` default off), provider lifecycle in `create_app` with constructor overrides for scripted test fakes. `trace_id` = request id until ticket 09 wires Langfuse. Provider transport failures surface as 503, distinct from abstention.

Review fixes landed: single Ollama client (both review axes), dedup keyed on the collapsed quote, shared test helpers (`worker_ctx`, `ScriptedLLM`, `BrokenLLM`) in conftest, README status refreshed. Live smoke on the pinned Ollama 0.40.18 with qwen2.5:7b-instruct: `ANSWER_SCHEMA` ($defs/$ref) accepted in format mode, real model returned a Pydantic-valid grounded answer citing the real chunk id with a verbatim quote. Cold first generation measured >120 s → `OLLAMA_TIMEOUT_S` raised to 300 s (warm calls are seconds).