# 15 — Reranker experiment: eval-driven iteration

Spec of record: `specs/rag-dd-platform-v1.md` (FR-12 optional rerank, build-order step 9, providers decision).

**What to build:** The iterate loop is demonstrated, not just claimed: a small in-process ONNX cross-encoder is implemented behind the existing Reranker interface, enabled by RERANK_ENABLED (default off). Two eval runs over the frozen 300+ document corpus — rerank off vs on — are recorded in Langfuse with the same dataset and git SHA, differing only in the reranker flag in the config hash. The README reports the delta (retrieval hit rate is the reranker's primary metric; faithfulness/citation movement noted) and the resulting decision: keep it on, keep it off, or tune further. Without the distractor corpus this delta would be noise — which is why this ticket sits behind the runner and the freeze.

**Blocked by:** 12 — Eval runner + leak gate.

**Status:** ready-for-agent

- [ ] ONNX cross-encoder implemented behind the Reranker interface; RERANK_ENABLED flag, default off
- [ ] Rerank changes only ranking of the already-authorized candidate set (ACL invariant test)
- [ ] Two comparable Langfuse runs (off/on) over the frozen 300+ corpus, config hash differing only in the reranker flag
- [ ] README reports the hit-rate delta and the keep/tune decision with reasoning
- [ ] Reranker latency impact measured and noted (query p95 with rerank on)
- [ ] Coverage gate ratcheted per the plan