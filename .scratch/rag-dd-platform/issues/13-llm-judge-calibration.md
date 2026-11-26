# 13 — LLM judge and calibration (human-gated)

Spec of record: `specs/rag-dd-platform-v1.md` (eval spec §2.11 faithfulness, judge decision).

**What to build:** Faithfulness is scored by the local qwen2.5:7b as judge with a strict rubric prompt (fraction of answer claims supported by the retrieved context, 0–1), posted per item into the Langfuse run alongside the deterministic metrics. Because a 7B judging its own output is noisy and self-lenient, the judge is calibrated against ~20 human labels: the agent drafts the labeled sample, the USER reviews and approves it (human gate), and judge–human agreement is computed and reported in the README. The calibration number is a first-class artifact — it bounds how much the faithfulness scores can be trusted and is itself part of the portfolio story.

**Blocked by:** 12 — Eval runner + leak gate.

**Status:** ready-for-agent

- [ ] Faithfulness judge runs per item with a strict rubric; scores posted to the Langfuse run
- [ ] ~20-item calibration sample agent-drafted and user-approved (human gate recorded)
- [ ] Judge–human agreement computed and reported in the README
- [ ] Judge configuration (model, rubric prompt version) included in the run's config hash
- [ ] Judge absent from CI critical path (smoke uses fakes); judge failures degrade scores gracefully, never crash a run
- [ ] Coverage gate ratcheted per the plan