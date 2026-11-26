# 12 — Eval runner: measured, comparable, leak-gated runs

Spec of record: `specs/rag-dd-platform-v1.md` (eval spec §2.11, AC-6, ACL gate).

**What to build:** The eval runner drives the HTTP API seam (same path as the demo) against the frozen 300+ document corpus — distractors included, because hit rate over a handful of fixtures is ceiling-bound and meaningless. It computes the deterministic metrics: retrieval_hit_rate@k, citation_accuracy, abstention_correctness, and acl_leak_rate, and TRACKS the abstention rate explicitly (a 7B model required to quote verbatim will abstain often; the rate is a monitored signal, not a failure). acl_leak_rate is a hard gate: any restricted chunk retrieved or cited by an unauthorized caller fails the run regardless of other scores. Each run is recorded as a Langfuse dataset run tagged with git SHA and a config hash (chunk size, embedding model, reranker flag, prompt version), with per-item scores posted, so any two runs are comparable. A small eval smoke runs in CI on the deterministic fake providers — free, fast, no GPU. Quality pass thresholds are set AFTER the first baseline run, not before.

**Blocked by:** 07 — Grounded answers; 09 — Tracing + Langfuse; 11 — Corpus freeze + eval dataset.

**Status:** ready-for-agent

- [ ] Runner drives the API seam over the frozen 300+ corpus with the approved dataset
- [ ] retrieval_hit_rate@k, citation_accuracy, abstention_correctness computed per run; abstention rate tracked and reported
- [ ] acl_leak_rate gate: any leak fails the run (test with a deliberately leaky fixture configuration proves the gate bites)
- [ ] Runs recorded in Langfuse tagged with git SHA + config hash; per-item scores posted; two runs demonstrably comparable (AC-6)
- [ ] CI eval smoke runs on fake providers, free and GPU-less
- [ ] First baseline run completed; quality thresholds proposed from it (user approves)
- [ ] Coverage gate ratcheted per the plan