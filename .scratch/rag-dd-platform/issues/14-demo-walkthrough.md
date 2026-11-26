# 14 — Demo walkthrough: the whole story in one command

Spec of record: `specs/rag-dd-platform-v1.md` (demo surface decision, stories 47–51).

**What to build:** A reviewer runs one script and watches the platform's guarantees happen: ingest the frozen fixtures → a tenant A member asks a real question and receives a cited answer → the restricted-file outsider asks the ACL-negative question and receives an abstention → the tenant B user asks and receives nothing → the admin PATCHes the ACL → the same outsider asks again and now receives the cited answer (AC-4 live) → Langfuse trace links for each step. The script uses httpx (no new dependencies), prints a readable transcript, and is reusable as an end-to-end smoke test. The README mirrors the same path manually with mint-token commands and Swagger, so a reviewer can explore any scenario by hand. Works offline once models are pulled; the frozen corpus guarantees the transcript is reproducible.

**Blocked by:** 08 — Live ACL grant/revoke; 09 — Tracing + Langfuse; 11 — Corpus freeze + eval dataset.

**Status:** ready-for-agent

- [ ] One command runs the full persona transcript end-to-end against the frozen fixtures
- [ ] Transcript shows: cited answer, outsider abstention, cross-tenant emptiness, live ACL grant flipping the answer, trace links
- [ ] No new dependencies (httpx already in the stack); script doubles as an e2e smoke test
- [ ] README walkthrough reproduces the same path manually via mint-token CLI + Swagger
- [ ] Demo works offline after initial model pull; no paid services anywhere in the path
- [ ] Coverage gate ratcheted per the plan