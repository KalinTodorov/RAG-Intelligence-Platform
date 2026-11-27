# 15 — Reranker experiment: eval-driven iteration

Spec of record: `specs/rag-dd-platform-v1.md` (FR-12 optional rerank, build-order step 9, providers decision).

**What to build:** The iterate loop is demonstrated, not just claimed: a small in-process ONNX cross-encoder is implemented behind the existing Reranker interface, enabled by RERANK_ENABLED (default off). Two eval runs over the frozen 300+ document corpus — rerank off vs on — are recorded in Langfuse with the same dataset and git SHA, differing only in the reranker flag in the config hash. The README reports the delta (retrieval hit rate is the reranker's primary metric; faithfulness/citation movement noted) and the resulting decision: keep it on, keep it off, or tune further. Without the distractor corpus this delta would be noise — which is why this ticket sits behind the runner and the freeze.

**Blocked by:** 12 — Eval runner + leak gate.

**Status:** done (2026-11-27; implementation e870eec, experiment reports + decision in the follow-up commit)

- [x] ONNX cross-encoder implemented behind the Reranker interface; RERANK_ENABLED flag, default off
- [x] Rerank changes only ranking of the already-authorized candidate set (ACL invariant test)
- [x] Two comparable Langfuse runs (off/on) over the frozen 300+ corpus, config hash differing only in the reranker flag
- [x] README reports the hit-rate delta and the keep/tune decision with reasoning
- [x] Reranker latency impact measured and noted (query p95 with rerank on)
- [x] Coverage gate ratcheted per the plan (15 → 85% per the ratchet table; suite 97.06%, 471 passed)

**Result:** keep OFF. hit_rate@8 0.941 → 0.853 (−0.088, primary metric), citation_accuracy
0.500 → 0.611, abstention_correctness 0.679 → 0.642, acl_leak_rate 0.0 both, faithfulness
0.783 → 0.909 (changed judged set). Query p95 12.48 s → 17.67 s; rerank span p95 3.29 s.
Runs `eval-v1-e870eec7-bd56144f-20261127T194500Z` (off) / `eval-v1-e870eec7-5f3f380e-20261127T200051Z` (on);
details + tuning hypothesis (512-token truncation of 600-token chunks) in eval/README.md.