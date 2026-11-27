# 14 — Demo walkthrough: the whole story in one command

Spec of record: `specs/rag-dd-platform-v1.md` (demo surface decision, stories 47–51).

**What to build:** A reviewer runs one script and watches the platform's guarantees happen: ingest the frozen fixtures → a tenant A member asks a real question and receives a cited answer → the restricted-file outsider asks the ACL-negative question and receives an abstention → the tenant B user asks and receives nothing → the admin PATCHes the ACL → the same outsider asks again and now receives the cited answer (AC-4 live) → Langfuse trace links for each step. The script uses httpx (no new dependencies), prints a readable transcript, and is reusable as an end-to-end smoke test. The README mirrors the same path manually with mint-token commands and Swagger, so a reviewer can explore any scenario by hand. Works offline once models are pulled; the frozen corpus guarantees the transcript is reproducible.

**Blocked by:** 08 — Live ACL grant/revoke; 09 — Tracing + Langfuse; 11 — Corpus freeze + eval dataset.

**Status:** done (2026-11-27)

- [x] One command runs the full persona transcript end-to-end against the frozen fixtures
- [x] Transcript shows: cited answer, outsider abstention, cross-tenant emptiness, live ACL grant flipping the answer, trace links
- [x] No new dependencies (httpx already in the stack); script doubles as an e2e smoke test
- [x] README walkthrough reproduces the same path manually via mint-token CLI + Swagger
- [x] Demo works offline after initial model pull; no paid services anywhere in the path
- [x] Coverage gate ratcheted per the plan (84 -> 85)

**Done notes:** `app/demokit.py` (seam-1 walkthrough logic, mypy-strict) + `scripts/demo.py`
(live wiring) + `tests/test_demo.py` (`demo_smoke`, run in the CI eval-smoke stage). Live run
PASS on real Ollama: member cited answer; outsider abstention; tenant B empty; admin grant of
`group:research` flips the outsider to a verbatim memo citation (42.50 USD/share, AC-4); revoke
restores the freeze; every query step's trace link resolves to a real Langfuse trace with all
FR-17 spans. The outsider's ACL question is scoped to the memo via `document_ids` so the flip is
deterministic on the CI fakes (the ACL still blocks the memo for the unauthorized caller). A
failure-injection test proves the smoke bites and restores the ACL even on failure. The demo
needs only the 12 committed fixtures (content-hash join, not the strict whole-corpus freeze
check), so it runs with or without the EDGAR corpus.