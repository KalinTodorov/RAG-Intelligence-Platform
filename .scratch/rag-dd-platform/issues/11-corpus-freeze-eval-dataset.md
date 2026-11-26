# 11 — Corpus freeze and eval dataset (human-gated)

Spec of record: `specs/rag-dd-platform-v1.md` (eval spec §2.11, corpus decision, near-zero-cost/agent-labor decision).

**What to build:** The evaluation corpus is frozen and the gold dataset is authored and approved. Freeze: a manifest of every eval-corpus document (committed fixtures + the EDGAR set) pinning document ids and SHA-256 content hashes — any later corpus change invalidates gold passages, so freeze gates both the runner and the demo. Dataset: the agent drafts 40–60 items over the fixtures (answerable / unanswerable / acl_negative, spread across the five seeded personas), optionally expanded over EDGAR documents with LLM-drafted questions whose every gold passage is PROGRAMMATICALLY verified to exist verbatim in its document before admission. Each item carries id, type, question, gold_document_ids, gold_passages, reference_answer (answerable only), caller identity, and restricted_document_ids (acl_negative only). The user reviews and approves the freeze and the items — this is the human gate; nothing downstream runs on unapproved gold. Drafting may start earlier, but admission requires the frozen corpus.

**Blocked by:** 10 — EDGAR scale.

**Status:** ready-for-agent

- [ ] Corpus manifest frozen: document ids + content hashes for fixtures and the EDGAR eval set
- [ ] 40–60 approved items covering all three types and the five personas
- [ ] Every gold passage verified verbatim against its document programmatically; verification report retained
- [ ] acl_negative items: the answer exists ONLY in a restricted fixture the item's caller cannot access
- [ ] Caller identities match the seeded personas exactly
- [ ] User approval recorded for the freeze and the dataset (human gate)
- [ ] Dataset versioned so runs can reference it immutably