# 13 — LLM judge and calibration (human-gated)

Spec of record: `specs/rag-dd-platform-v1.md` (eval spec §2.11 faithfulness, judge decision).

**What to build:** Faithfulness is scored by the local qwen2.5:7b as judge with a strict rubric prompt (fraction of answer claims supported by the retrieved context, 0–1), posted per item into the Langfuse run alongside the deterministic metrics. Because a 7B judging its own output is noisy and self-lenient, the judge is calibrated against ~20 human labels: the agent drafts the labeled sample, the USER reviews and approves it (human gate), and judge–human agreement is computed and reported in the README. The calibration number is a first-class artifact — it bounds how much the faithfulness scores can be trusted and is itself part of the portfolio story.

**Blocked by:** 12 — Eval runner + leak gate.

**Status:** done (2026-11-27)

- [x] Faithfulness judge runs per item with a strict rubric; scores posted to the Langfuse run
- [x] ~20-item calibration sample agent-drafted and user-approved (human gate recorded)
- [x] Judge–human agreement computed and reported in the README
- [x] Judge configuration (model, rubric prompt version) included in the run's config hash
- [x] Judge absent from CI critical path (smoke uses fakes); judge failures degrade scores gracefully, never crash a run
- [x] Coverage gate ratcheted per the plan

Evidence: live run `eval-v1-527163b9-bd56144f-20261127T180006Z` PASS (leak 0.0,
faithfulness 0.783 over 23 judged items; recording verified in ClickHouse).
Calibration v1: 20 items / 31 claims, user-approved 2026-11-27 — claim
agreement 0.839, exact item match 0.80, mean |diff| 0.142, bias +0.042
(`eval/calibration-report.json`, approval record in `eval/README.md`).
Coverage gate stays 84 per the ratchet plan (14 → 85).