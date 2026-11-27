# 11 — Corpus freeze and eval dataset (human-gated)

Spec of record: `specs/rag-dd-platform-v1.md` (eval spec §2.11, corpus decision, near-zero-cost/agent-labor decision).

**What to build:** The evaluation corpus is frozen and the gold dataset is authored and approved. Freeze: a manifest of every eval-corpus document (committed fixtures + the EDGAR set) pinning document ids and SHA-256 content hashes — any later corpus change invalidates gold passages, so freeze gates both the runner and the demo. Dataset: the agent drafts 40–60 items over the fixtures (answerable / unanswerable / acl_negative, spread across the five seeded personas), optionally expanded over EDGAR documents with LLM-drafted questions whose every gold passage is PROGRAMMATICALLY verified to exist verbatim in its document before admission. Each item carries id, type, question, gold_document_ids, gold_passages, reference_answer (answerable only), caller identity, and restricted_document_ids (acl_negative only). The user reviews and approves the freeze and the items — this is the human gate; nothing downstream runs on unapproved gold. Drafting may start earlier, but admission requires the frozen corpus.

**Blocked by:** 10 — EDGAR scale.

**Status:** done (user approved 2026-11-27; record in eval/README.md)

- [x] Corpus manifest frozen: document ids + content hashes for fixtures and the EDGAR eval set
- [x] 40–60 approved items covering all three types and the five personas (53 items, approved 2026-11-27)
- [x] Every gold passage verified verbatim against its document programmatically; verification report retained
- [x] acl_negative items: the answer exists ONLY in a restricted fixture the item's caller cannot access
- [x] Caller identities match the seeded personas exactly
- [x] User approval recorded for the freeze and the dataset (human gate)
- [x] Dataset versioned so runs can reference it immutably

**Implementation notes (2026-11-27):** freeze = `eval/corpus-manifest.json` (323 docs:
320 EDGAR + 9 committed AAPL/AMD/IBM fixtures byte-identical to their EDGAR twins + 3
synthetic restricted memos), built by `scripts/freeze_corpus.py`, pure logic in
`app/evalkit.py`. Dataset = `eval/dataset-v1.json` (34 answerable / 9 acl_negative /
10 unanswerable across all five personas). `scripts/verify_eval_dataset.py` scanned all
323 documents: every gold passage verbatim in a single production chunk (citation-verifier
match rule), acl_negative passages absent corpus-wide outside their gold set, unanswerable
absent-fact probes absent corpus-wide; report = `eval/verification-report.json` (pins
dataset + manifest SHA-256). CI-safe subset: `tests/test_eval_dataset.py`. Coverage gate
ratcheted 82 → 84. Approval record lives in `eval/README.md`. Fixture set = 9 filings
(3 companies × 3 years, the spec's "~10–20" floor within tilde tolerance) + 3 memos =
12 committed fixture documents; unanswerable items require evidence (absent_probes or a
cross-tenant caller), enforced by the validator.