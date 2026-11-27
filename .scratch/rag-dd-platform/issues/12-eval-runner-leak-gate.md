# 12 — Eval runner: measured, comparable, leak-gated runs

Spec of record: `specs/rag-dd-platform-v1.md` (eval spec §2.11, AC-6, ACL gate).

**What to build:** The eval runner drives the HTTP API seam (same path as the demo) against the frozen 300+ document corpus — distractors included, because hit rate over a handful of fixtures is ceiling-bound and meaningless. It computes the deterministic metrics: retrieval_hit_rate@k, citation_accuracy, abstention_correctness, and acl_leak_rate, and TRACKS the abstention rate explicitly (a 7B model required to quote verbatim will abstain often; the rate is a monitored signal, not a failure). acl_leak_rate is a hard gate: any restricted chunk retrieved or cited by an unauthorized caller fails the run regardless of other scores. Each run is recorded as a Langfuse dataset run tagged with git SHA and a config hash (chunk size, embedding model, reranker flag, prompt version), with per-item scores posted, so any two runs are comparable. A small eval smoke runs in CI on the deterministic fake providers — free, fast, no GPU. Quality pass thresholds are set AFTER the first baseline run, not before.

**Blocked by:** 07 — Grounded answers; 09 — Tracing + Langfuse; 11 — Corpus freeze + eval dataset.

**Status:** done (2026-11-27; baseline + thresholds user-approved, record in eval/README.md)

- [x] Runner drives the API seam over the frozen 300+ corpus with the approved dataset
- [x] retrieval_hit_rate@k, citation_accuracy, abstention_correctness computed per run; abstention rate tracked and reported
- [x] acl_leak_rate gate: any leak fails the run (test with a deliberately leaky fixture configuration proves the gate bites)
- [x] Runs recorded in Langfuse tagged with git SHA + config hash; per-item scores posted; two runs demonstrably comparable (AC-6) — both official runs carry all 53 items with per-item scores on the app's own query traces; `.scratch/compare_runs.py` re-verified 53/53 comparable live 2026-11-27
- [x] CI eval smoke runs on fake providers, free and GPU-less
- [x] First baseline run completed; quality thresholds proposed from it (user approves) — two official runs, both PASS; floors 0.85 / 0.40 / 0.60 approved 2026-11-27, written to eval/thresholds.json
- [x] Coverage gate ratcheted per the plan (12–13 hold at 84 per the README ratchet; app/evalrun.py at 97%, suite 98.6%)

**Implementation notes (2026-11-27):** pure scoring + runner + Langfuse adapters in
`app/evalrun.py`; live driver `scripts/run_eval.py` (report → `eval/runs/<name>.json`);
`scripts/ingest_fixtures.py` brings the 3 frozen restricted memos into the live corpus
(idempotent, hash dedup). Retrieval visibility = ids-only `retrieved_document_ids` in the
query trace output (AC-9 safe); `DocumentSummary.content_hash` exposes the freeze's
stable join at the API seam; `PROMPT_VERSION` in app/generation.py. Config hash covers
chunk window, embed model, LLM, reranker flag, prompt version, provider_mode, top_k.
Leak gate proven at seam 1 by a LeakyReranker that PROMOTES a restricted memo chunk into
an outsider's top-k (rerank_enabled=True) — bites on citation AND retrieval-only paths.
CI smoke (`pytest -m eval_smoke`, dedicated CI stage) runs the fixture-reachable subset
on an ISOLATED Postgres holding exactly the 12 fixtures (the shared session DB holds
other tests' documents = corpus drift). Live corpus prepared: 323/323 frozen docs ready,
7 leftover proof artifacts removed with user approval. Metric definitions + run identity:
eval/README.md.

Baseline shakeout finding: Ollama's default 4096 serving context truncates a top_k=8
prompt of 600-token chunks (~5k tokens) — sources discarded mid-generation, degenerate
loop on acl-retention-cliff bounded by the 300 s provider timeout → 503 → the runner
failed loudly as designed. Fix: OLLAMA_CONTEXT_LENGTH=8192 in compose (fits the 8 GB
VRAM budget); official runs use it. Two-axis code review (standards + spec) run against
953b2be; findings fixed: eval_smoke marker on the leak proofs, bidirectional-match doc
attribution, shared trace-output helper + config mapping, leaked_documents naming,
order-independent drift test, live visibility drift check, top_k in the config hash,
git_dirty in the report.

Completion (2026-11-27, user approvals recorded in eval/README.md): two official baseline
runs (git 136f3f85 — run 2 git_dirty=true with the recorder fix in tree, config ce9d4592,
dataset v1, 8192 serving context) both PASS —
hit_rate@8 0.941, citation 0.526/0.550, abstention_correct 0.679/0.698, acl_leak_rate 0.0;
reports committed under eval/runs/. Approved regression floors written to
eval/thresholds.json (0.85 / 0.40 / 0.60; leak gate stays hard, abstention never gated),
pinned to the two baseline reports by a seam-3 test. Run-level scores now post via the
SYNCHRONOUS score API (CreateScoreRequest with datasetRunId) — Langfuse v3 persists
trace-less scores but its REST read API never lists them; verify in ClickHouse, never
backfill on an empty REST list. The earlier misdiagnosis backfill created 10 duplicates +
1 probe; all 11 deleted with user approval, one clean score set per run verified in
ClickHouse. AC-6 re-proven live: .scratch/compare_runs.py, 53/53 items comparable, per-item
scores on the app's own traces in both runs. Dominant quality gap: 7B over-abstains on
~14/34 answerable items — ticket 13's territory, not a threshold problem.