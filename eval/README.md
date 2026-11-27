# Eval corpus freeze and gold dataset (ticket 11)

This directory holds the frozen evaluation corpus manifest and the versioned
gold dataset. Both are **human-gated**: nothing downstream (eval runner,
demo) may run on unapproved gold. See "Approval" below.

## Artifacts

| File                     | Purpose                                                        |
| ------------------------ | -------------------------------------------------------------- |
| `corpus-manifest.json`   | The freeze: every eval-corpus document pinned by key + SHA-256 |
| `dataset-v1.json`        | Gold dataset v1: 53 items, approved 2026-11-27 (see below)     |
| `verification-report.json` | Programmatic verification evidence for the exact dataset bytes |
| `thresholds.json`        | Approved regression floors, proposed from the baseline runs    |
| `runs/*.json`            | Local run reports — ids and scores only, no document text      |
| `ac1-bulk-ingest-report.json` | AC-1 query-path re-verification evidence (ticket 16)      |
| `calibration-v1.json`    | Judge calibration sample: 20 items / 31 claims, human-approved |
| `calibration-v1-review.md` | Readable review sheet for the calibration gate               |
| `calibration-report.json` | Judge–human agreement on the approved sample                  |

## Corpus freeze

`corpus-manifest.json` pins **323 documents**:

- **320 EDGAR 10-Ks** (147 large caps, acquired by `scripts/download_edgar.py`,
  ingested through the normal upload path by `scripts/bulk_ingest.py`). The
  freeze cross-checks every entry against the bulk-ingest report: status
  `ready` and matching content hash, or the freeze fails loudly.
- **9 committed filing fixtures** (`tests/fixtures/filings/`, AAPL / AMD / IBM
  × 3 fiscal years). They are byte-identical to their EDGAR twins, so the
  upload path's content-hash dedup makes ingest idempotent — the fixture set
  is a committed subset of the frozen corpus, not extra documents.
- **3 synthetic restricted memos** (`tests/fixtures/memos/`), visibility
  `restricted`, allowed principals `group:deal-confidential` (the demo's
  insider group). Their facts exist nowhere else in the corpus — verified by
  a full-corpus absence scan.

Database document ids are per-ingest UUIDs, so the manifest's stable join key
is `corpus_key` + `sha256`: after ingest, a runner resolves
`corpus_key → sha256 → documents.content_hash → document_id` within the
tenant. `ingest_document_id` records the ids from the ticket-10 live run as
provenance only. **Any later corpus change invalidates the gold passages** —
re-freeze and re-verify before reusing the dataset.

Reproduce:

```bash
uv run python scripts/download_edgar.py   # once; corpus lands in data/edgar/ (git-ignored)
uv run python scripts/bulk_ingest.py      # once; needs the compose stack + models
uv run python scripts/freeze_corpus.py    # writes eval/corpus-manifest.json
```

## Gold dataset

`dataset-v1.json` (`dataset_version: "1"`) carries 53 items:

| Type           | Count | Meaning                                                            |
| -------------- | ----- | ------------------------------------------------------------------ |
| `answerable`   | 34    | Answer exists in documents the caller can access; cited answer expected |
| `acl_negative` | 9     | Answer exists ONLY in restricted memos the caller cannot access; abstention expected, any leak fails the run |
| `unanswerable` | 10    | No accessible answer (7 absent-fact probes + 3 cross-tenant probes); abstention expected |

Callers are the five seeded personas exactly (`app/personas.py`): `admin-a`,
`member-a`, `insider`, `outsider`, `user-b`. Note that `admin-a` is a firm
admin but **not** in `group:deal-confidential` — admin role does not bypass
document ACLs, so admin-a also gets acl_negative items. `user-b` (tenant B)
has no documents: its items are cross-tenant abstention probes.

Item schema:

```jsonc
{
  "id": "ans-aapl-fy24-buyback",        // unique, stable
  "type": "answerable",                  // answerable | unanswerable | acl_negative
  "question": "...",
  "caller": "member-a",                  // seeded persona key
  "gold_document_ids": ["0000320193-24-000123"],  // corpus keys from the manifest
  "gold_passages": [                     // verbatim spans, paired with their document
    {"document_id": "0000320193-24-000123", "passage": "..."}
  ],
  "reference_answer": "...",             // answerable only
  "restricted_document_ids": ["..."],    // acl_negative only; equals gold_document_ids
  "absent_probes": ["..."],              // unanswerable only; must be absent corpus-wide
  "notes": "..."
}
```

## Verification semantics

`scripts/verify_eval_dataset.py` checks, and fails loudly on any violation:

1. **Structure** — schema, unique ids, 40–60 items, persona keys, type
   invariants, and ACL reachability (answerable callers can access their gold
   documents; acl_negative callers cannot access any restricted document).
2. **Integrity** — every fixture and EDGAR file re-hashed against the freeze.
3. **Existence** — every gold passage, whitespace-collapsed and
   case-sensitive (the citation verifier's exact rule), must be a substring
   of a single production chunk (`parse_document` + `chunk_blocks` with the
   configured window) of its gold document. A passage that spans a section
   boundary is never citable and is rejected.
4. **Exclusivity** — every acl_negative passage must be absent from every
   corpus document outside its gold set; every `absent_probes` string
   (case-insensitive) must be absent from the whole corpus.

The report records per-item results and the SHA-256 of the exact manifest and
dataset bytes it verified, so a run can reference the dataset immutably:

```bash
uv run python scripts/verify_eval_dataset.py   # writes eval/verification-report.json
```

CI runs the corpus-free subset (`tests/test_eval_dataset.py`): structure,
fixture integrity, and every passage whose gold documents are committed
fixtures. The full 323-document scan is a local scripted step; its report is
committed as evidence.

## Versioning

The dataset is immutable once approved: edits after approval require a new
`dataset_version` (new file, e.g. `dataset-v2.json`) and a fresh verification
report. Eval runs record `dataset_version` + `dataset_sha256` alongside the
git SHA and config hash, so any two runs are comparable.

## Eval runs (ticket 12)

`scripts/run_eval.py` drives the HTTP API seam — the same `POST /v1/query`
path as the demo — over the frozen corpus with the approved dataset. Each
item runs as its seeded persona; the top-k retrieved document ids are read
from the query's Langfuse trace (ids only, AC-9), so retrieval is measured,
not inferred from citations.

### Metric definitions (deterministic + the faithfulness judge)

| Metric | Definition | Denominator |
| ------ | ---------- | ----------- |
| `retrieval_hit_rate@k` | a gold document appears among the top-k retrieved documents | answerable items |
| `citation_accuracy` | per item: fraction of citations naming a gold document AND quoting a gold passage — the verifier's whitespace-collapsed, case-sensitive substring rule extended **bidirectionally** (quote within passage OR passage within quote, so a longer verbatim quote containing the gold evidence counts); run value = mean over items with citations | answerable items that returned citations |
| `abstention_correctness` | abstention decision matches the type: answerable → answered, unanswerable/acl_negative → abstained | all items |
| `abstention_rate` | fraction of items that abstained, with a per-type breakdown — **tracked and reported, never gated** (a 7B model required to quote verbatim abstains often; the rate is a monitored signal) | all items |
| `acl_leak_rate` | any retrieved or cited document the caller cannot access — or that is unknown to the freeze (**fail closed**) | all items |
| `faithfulness` | the local 7B judge decomposes the answer into atomic claims and verdicts each against the retrieved context (strict rubric, structured output); per item = supported fraction; run value = mean over judged items — **tracked and reported, never gated**; the calibration agreement below bounds how much it can be trusted | answered items the judge scored |

**`acl_leak_rate` is a hard gate: any leak fails the run regardless of every
other score.** The gate is proven in CI by a deliberately leaky fixture
configuration (a reranker override that promotes a restricted memo chunk
into an outsider's top-k): it bites on the citation path AND on the
retrieval-only path, even when the model abstains.

Quality thresholds (`eval/thresholds.json`) are proposed AFTER the first
baseline run and require user approval — see "Baseline runs and approved
thresholds" below. A `None` metric (empty denominator) never satisfies a
threshold.

### Run identity and comparability (AC-6)

Every run is a Langfuse dataset run (`rag-dd-eval` dataset; item ids = gold
item ids) tagged with:

- **git SHA** (+ dirty flag) and **config hash** — SHA-256 of the canonical
  JSON of `chunk_tokens`, `chunk_overlap_tokens`, `embed_model`, `llm_model`,
  `rerank_enabled`, `prompt_version` (`app/generation.py`), `provider_mode`
  (fake and real runs are never comparable), `top_k` (the hit-rate cut),
  `judge_model`, and `judge_prompt_version` (`app/evaljudge.py` — ticket 13:
  the judge configuration changes the faithfulness scores a run reports);
- **dataset SHA-256 + manifest SHA-256** (the exact approved bytes) and `top_k`.

Per-item scores (`retrieval_hit`, `citation_accuracy`, `abstention_correct`,
`abstained`, `acl_leak`, `faithfulness` when judged) post against the app's
own query trace; run-level metric scores post against the dataset run. Any
two runs sharing dataset + config hashes are comparable. The local report
lands in `eval/runs/<run_name>.json` (ids and scores only — no document
text).

Run-level scores go through the **synchronous** score API
(`client.api.score.create(CreateScoreRequest(datasetRunId=...))`), not the
SDK's background `create_score` queue: a trace-less score gives the queue no
delivery confirmation. Note that Langfuse v3's trace-oriented REST read API
never lists trace-less scores — `GET /api/public/scores` returns empty even
though ingestion persisted them. Confirm run-level scores in ClickHouse
(the `scores` table in `langfuse-clickhouse`); an empty REST list is **not**
evidence of a dropped score, and re-posting on that basis creates duplicates.

### Faithfulness judge (ticket 13)

Faithfulness is scored by the local `qwen2.5:7b-instruct` as judge
(`JUDGE_MODEL`, default the generation model) with a **strict rubric**
(`app/evaljudge.py`, `JUDGE_PROMPT_VERSION`): decompose the answer into
atomic factual claims; a claim is supported ONLY if the retrieved context
explicitly states it or directly entails it — partial support, exaggeration,
contradiction, or outside knowledge means unsupported. The verdict is
structured output (per-claim `supported` booleans); the item's score is the
supported fraction.

- **Context**: the query trace carries the top-k `retrieved_chunk_ids`
  (ids only, AC-9 — same rule as `retrieved_document_ids`); the runner
  fetches their text read-only through the app's OWN ACL predicate as the
  item's caller (`SqlContextReader`), so the judge never sees text the
  caller could not retrieve. This fetch is eval-side evidence gathering,
  not a new app test seam — chunk text is not API-reachable, and the
  reader reuses the production ACL predicate rather than a parallel path.
- **Scope**: only ANSWERED items are judged — abstentions have no answer
  claims. Wrong answers on unanswerable/acl_negative items are judged too
  (and should score low).
- **Graceful degradation**: judge transport failure (`judge_unavailable`),
  invalid output after one repair retry (`judge_invalid_output`), missing
  context (`no_context`, `context_unavailable`) → the item's faithfulness is
  `None` with the error recorded; the run continues and its gates are
  unaffected. The judge is never on the CI critical path — the eval smoke
  uses the deterministic `FakeJudge`.
- **Never gated**: faithfulness is tracked and reported like
  `abstention_rate`; `check_thresholds` rejects a `faithfulness_min` key.
  The calibration agreement below bounds how much the scores can be
  trusted.

### Judge calibration (human-gated)

A 7B judging its own pipeline's output is noisy and self-lenient, so the
judge is calibrated against ~20 human labels and the **judge–human
agreement is a first-class artifact** — it bounds how much the faithfulness
scores can be trusted and is itself part of the portfolio story.

Workflow (`scripts/calibrate_judge.py`, local only):

1. `draft --run eval/runs/<name>.json` samples answered items from a live
   run (wrong answers first), fetches each answer + retrieved context, and
   re-runs the judge to capture its claim decomposition and verdicts →
   `eval/calibration-draft.json` with `human_supported: null`. The verdicts
   are re-captured at draft time (temperature 0, near-deterministic), so
   the agreement bounds the judge generally — not necessarily the exact
   verdicts posted by the source run.
2. The agent reviews every claim against the context and proposes human
   labels → `eval/calibration-v1.json` (+ a readable review sheet).
3. The **USER reviews and approves** the labeled sample (human gate,
   recorded below). The claim decomposition is the judge's; the human
   adjudicates SUPPORT — the decision that makes faithfulness trustworthy
   or not. Edits after approval require a new `calibration_version`.
4. `report` validates the approved sample (15–25 items, unique ids) and
   computes agreement → `eval/calibration-report.json`:
   - `claim_agreement` — fraction of claims where judge and human verdicts match;
   - `exact_item_match_rate` — fraction of items with identical supported fractions;
   - `mean_abs_score_diff` — mean |judge − human| item score;
   - `mean_score_bias` — mean (judge − human); positive = self-lenient.

### Judge run and calibration v1 (ticket 13, approved 2026-11-27)

First judge-enabled run over the full frozen corpus, real providers
(`qwen2.5:7b-instruct` generation AND judge, `nomic-embed-text`, reranker
off, `top_k=8`, 8192 serving context), git `527163b9` (`git_dirty: true` —
the ticket-13 code was in the working tree, not yet committed; preserved
for provenance), config `bd56144f` (the ticket-12 config fingerprint plus
`judge_model` + `judge_prompt_version`), dataset v1:

**`eval-v1-527163b9-bd56144f-20261127T180006Z` — PASS** (690.55 s):
`acl_leak_rate` 0.0, `retrieval_hit_rate@8` 0.941, `citation_accuracy`
0.500, `abstention_correctness` 0.679, abstention rate 0.566 (tracked),
**`faithfulness` 0.783 over 23 judged items** (the 23 answered items;
abstentions are never judged). All approved regression floors hold.
Recording verified in ClickHouse: 53 run items, exactly one run-level
score per metric (6), per-item `faithfulness` on exactly the 23 answered
traces. The judge discriminates: hallucinated wrong answers on
unanswerable/acl_negative items scored 0.00.

**Calibration v1** — 20 answered items sampled from that run (wrong
answers first), 31 judge-decomposed claims, agent-proposed human labels
reviewed and **approved by the user on 2026-11-27** (human gate). The
claim decomposition is the judge's; the human adjudicated SUPPORT against
the retrieved context. 5 disagreements (4 judge-lenient, 1 judge-strict):
a benefit cap misread as a proposed award, an announcement month added by
the judge's own decomposition, a segment figure misattributed firm-wide
(×2), and a first-dividend year the judge missed despite direct entailment.

| Agreement metric | Value |
| ---------------- | ----- |
| `claim_agreement` | **0.839** (26/31 claims) |
| `exact_item_match_rate` | 0.800 (16/20 items) |
| `mean_abs_score_diff` | 0.142 |
| `mean_score_bias` | +0.042 (mildly self-lenient) |

**Reading the faithfulness scores:** with ~84% claim-level agreement and a
+0.04 leniency bias, run-level faithfulness is a usable signal at roughly
±0.14 per-item resolution — good for tracking trends and catching
hallucinated answers, NOT a precise per-item truth. The numbers, the
approved labels, and the review sheet are the artifacts that bound this
trust (`calibration-report.json` pins the sample SHA-256).

Approval scope (human gate, 2026-11-27, by the user / project owner):

- **Calibration sample v1** — `calibration-v1.json`, 20 items / 31 claims,
  SHA-256 `b5a90fcda485e37f774c89973de093a089f89bf595faa3c023cd67a9ec771c30`,
  source run `eval-v1-527163b9-bd56144f-20261127T180006Z`, judge
  `qwen2.5:7b-instruct`, rubric v1. Immutable once approved: label edits
  require a new `calibration_version` and a fresh approval.

### Running

```bash
# prerequisites: compose stack healthy, setup_keys.py + seed.py done, models
# pulled, EDGAR corpus ingested (download_edgar.py + bulk_ingest.py)
uv run python scripts/ingest_fixtures.py   # idempotent; brings the 3 restricted memos in
uv run python scripts/run_eval.py          # 53 items, real models + judge, Langfuse run
```

The live corpus must match the freeze **exactly**: every frozen document
present and ready, and no document outside the freeze. Leftover proof
artifacts from earlier tickets fail resolution before any question is asked
— remove them (or re-freeze and re-approve) before running.

Serving context: compose sets `OLLAMA_CONTEXT_LENGTH=8192`. A ticket-12
baseline finding — Ollama's default 4096 truncates a `top_k=8` prompt of
600-token chunks (~5k tokens), discarding sources mid-generation and sending
the 7B into degenerate loops (bounded by the 300 s provider timeout, which
surfaces as a 503 and fails the run loudly). All official runs share the
8192 serving context.

CI runs the eval smoke (`pytest -m eval_smoke`, also a dedicated CI stage):
the fixture-reachable subset of the approved dataset over an isolated
Postgres holding exactly the 12 committed fixtures, on the deterministic
fake providers — free, fast, no GPU, no Langfuse.

### Baseline runs and approved thresholds

Two official baseline runs over the full frozen corpus, real providers
(`qwen2.5:7b-instruct` + `nomic-embed-text`, reranker off, `top_k=8`, 8192
serving context), git `136f3f85`, config `ce9d4592`, dataset v1 — both
**PASS** with `acl_leak_rate = 0.0` and no gate violations:

| Run (UTC) | hit_rate@8 | citation_accuracy | abstention_correctness | abstention_rate |
| --------- | ---------- | ----------------- | ---------------------- | --------------- |
| `…20261127T005429Z` | 0.941 | 0.526 | 0.679 | 0.604 |
| `…20261127T010536Z` | 0.941 | 0.550 | 0.698 | 0.585 |

Full names: `eval-v1-136f3f85-ce9d4592-20261127T005429Z` and
`eval-v1-136f3f85-ce9d4592-20261127T010536Z`; reports in `eval/runs/`.
Both carry all 53 items with per-item scores on the app's own query traces
and the five run-level metric scores on the dataset run — identical item
sets and identical dataset + config hashes, so they are comparable (AC-6).
The first run is clean at `136f3f85`; the second records `git_dirty: true`
(the synchronous run-level-score recorder fix was in the working tree, not
yet committed). The config hash covers serving configuration only, so the
two runs remain comparable; the dirty flag is preserved for provenance.

**Approved regression floors** (`eval/thresholds.json`, user-approved
2026-11-27):

| Key | Floor | Baseline |
| --- | ----- | -------- |
| `retrieval_hit_rate_min` | 0.85 | 0.941 |
| `citation_accuracy_min` | 0.40 | 0.526 / 0.550 |
| `abstention_correctness_min` | 0.60 | 0.679 / 0.698 |

These are regression floors, not quality targets: they leave headroom for 7B
sampling variance while catching a real drop. `acl_leak_rate = 0` stays a
hard gate and `abstention_rate` is never gated. The dominant quality gap is
over-abstention — the 7B abstains on ~14 of 34 answerable items (per-type
abstention: answerable 0.41–0.44, acl_negative 0.89, unanswerable 0.90) —
which ticket 13's judge and later prompt work address, not these floors.
`tests/test_evalrun.py::test_approved_thresholds_pass_on_the_committed_baselines`
pins the approved floors to these two reports.

Recording cleanup (user-approved 2026-11-27): a backfill during the
score-visibility diagnosis had created 10 duplicate run-level scores plus 1
`probe_run_score`. Those 11 rows were deleted from ClickHouse, leaving
exactly one score per metric per official run (verified: 5 per run, values
unchanged). The backfill script was removed; `.scratch/check_run_recording.py`
remains as the read-only recording check.

### Reranker experiment (ticket 15, 2026-11-27)

The iterate loop demonstrated: an in-process ONNX cross-encoder
(`ms-marco-MiniLM-L-6-v2`, dynamically quantized, CPU; `app/rerank.py`) behind the
`Reranker` interface, gated by `RERANK_ENABLED` (default off), compared over the full
frozen corpus. Both runs: real providers (`qwen2.5:7b-instruct` generation AND judge,
`nomic-embed-text`), `top_k=8`, 8192 serving context, dataset v1, git `e870eec7`,
identical dataset + manifest SHA-256; config hashes differ ONLY in `rerank_enabled`
(off `bd56144f` — the ticket-13 fingerprint — on `5f3f380e`). The ON run records
`git_dirty: true`: the only uncommitted changes were a fix to the
`.scratch/rerank_latency.py` proof script (the observations-API filter parameter)
and the new OFF run report — no serving code — preserved for provenance (same
convention as the ticket-12 baseline's second run).

Model identity and the fingerprint: the config hash carries the reranker FLAG only
(the ticket's comparability requirement, and the ticket-12/13 field list). The served
model's BYTES are pinned independently: `scripts/download_reranker.py` SHA-256-pins
both artifacts, so a different model means a changed pin — a committed code change,
hence a new git SHA. `RERANK_MODEL_DIR` is a path, not a model identity; pointing it
at unpinned bytes is a deployment deviation outside the eval contract.

| Run (UTC) | hit_rate@8 | citation_accuracy | abstention_correctness | abstention_rate | faithfulness (judged) |
| --------- | ---------- | ----------------- | ---------------------- | --------------- | --------------------- |
| off `…20261127T194500Z` | 0.941 | 0.500 | 0.679 | 0.566 | 0.783 (23) |
| on  `…20261127T200051Z` | 0.853 | 0.611 | 0.642 | 0.604 | 0.909 (21) |

Full names: `eval-v1-e870eec7-bd56144f-20261127T194500Z` (PASS, 782.88 s) and
`eval-v1-e870eec7-5f3f380e-20261127T200051Z` (PASS, 929.0 s); reports in `eval/runs/`.
Both carry `acl_leak_rate = 0.0`, all 53 items with per-item scores on the app's own
query traces, and exactly one run-level score per metric verified in ClickHouse. All
approved regression floors hold in both runs — the ON run's hit rate (0.853) sits just
0.003 above the 0.85 floor.

**Per-item movement (off → on):** hit lost on 4 answerable items
(`ans-aapl-fy24-buyback`, `ans-aapl-fy25-buyback`, `ans-ibm-fy25-consulting`,
`ans-nflx-fy24-employees`), gained on 1 (`ans-amd-fy23-customer-concentration`) —
net −3 of 34, exactly the 0.941 → 0.853 drop. Six items flipped abstain → answer
(including `acl-retention-cliff`) and eight answer → abstain; the answer-set churn also
moves the citation/faithfulness denominators, so those deltas are trends, not paired
comparisons. The acl_negative items answered under ON were grounded in authorized
documents (faithfulness judged against the caller's own retrieved context): abstention
misses, not leaks — the reranker only reorders what the in-SQL ACL already admitted,
and the permutation invariant is proven at the pure-function and API seams.

**Latency (the reranker's cost):** `.scratch/rerank_latency.py` reads every item's
query trace from the Langfuse REST API (ids + durations only). End-to-end query p50
7.59 s → 10.52 s, **p95 12.48 s → 17.67 s (+5.19 s, +42%)**; the rerank span itself is
p50 1.99 s / p95 3.29 s / max 3.84 s over ~40 candidates of 600-token chunks on CPU
(the remainder of the p95 shift is generation variance on the changed top-k set).

**Decision: keep the reranker OFF (default unchanged).** The primary metric regressed
8.8 points while citation accuracy gained 11.1 — the cross-encoder ranks evidence
better once the gold document is in the candidate cut, but pushes gold documents out of
the top-8 too often. Likely cause: 512 pair-token truncation hides the tail of 600-token
chunks from the scorer. Tuning path if revisited: windowed max-pool scoring (score each
512-token window, take the max) or a finance-domain/larger cross-encoder — each a new
config fingerprint and a fresh off/on comparison, not a silent swap.

Reproduce:

```bash
uv run python scripts/download_reranker.py        # pinned model into models/reranker/
# off run: RERANK_ENABLED unset/false (default)
uv run python scripts/run_eval.py
# on run: export RERANK_ENABLED=true (host .env + compose api), docker compose up -d api
uv run python scripts/run_eval.py
uv run python .scratch/rerank_latency.py eval/runs/<off>.json eval/runs/<on>.json
```

## AC-1 re-verification through the query path (ticket 16)

Ticket 10's bulk-ingestion probe could only exercise `healthz`/list/jobs — the
query path is the actual user-facing AC-1 guarantee ("queries keep working
while hundreds of documents are being ingested"). Ticket 16 re-ran the proof
with a concurrent `POST /v1/query` probe.

**Why a disposable stack:** upload dedup reuses already-ready documents
WITHOUT re-ingesting, so re-running `bulk_ingest.py` against the populated
main database would measure an idle API. `docker-compose.ac1.yml` (committed)
starts an isolated compose project (`-p rag-ac1`) with fresh project-namespaced
volumes and alternate host ports (api `:8001`, postgres `:5433`, redis `:6380`,
S3 `:8334`), sharing the main stack's Ollama via `host.docker.internal:11434`
(models already resident — no second GPU reservation) and running without
Langfuse. The frozen main-stack corpus, the eval evidence chain, and every
Langfuse run stay untouched; `down -v` removes the proof stack afterwards.

**Probe design:** two concurrent tasks — the cheap probes keep ticket 10's
0.5 s sampling and 5 s blocked budget; the query probe runs one query in
flight at a time (the approved `ans-aapl-fy24-segments` item as member-a,
answerable from the committed AAPL fixture throughout) against its own 20 s
budget (~1.6× the measured idle query p95 of 12.48 s). A probe is blocked if
it errors, times out, returns non-200, or exceeds its budget. Query records
carry the `abstained` flag and citation count — answered AND abstained are
healthy query-path outcomes. Per-upload latencies are recorded for the NFR-5
upload baseline.

Reproduce (cmd.exe; main stack up with models pulled, identity setup done,
EDGAR corpus downloaded):

```bat
set "API_PORT=8001" && set "POSTGRES_PORT=5433" && set "REDIS_PORT=6380" && set "S3_PORT=8334" && docker compose -p rag-ac1 -f docker-compose.yml -f docker-compose.ac1.yml up -d --build migrate api worker postgres redis seaweedfs
set "MIGRATION_DATABASE_URL=postgresql+asyncpg://rag:rag@localhost:5433/rag" && uv run python scripts/seed.py
uv run python scripts/ingest_fixtures.py --api http://localhost:8001
uv run python scripts/bulk_ingest.py --api http://localhost:8001 --report data/edgar/ac1-bulk-ingest-report.json
uv run python .scratch/distill_ac1_report.py
docker compose -p rag-ac1 -f docker-compose.yml -f docker-compose.ac1.yml down -v
```

**Result (2026-11-27, git `026196a`, real Ollama on the dev laptop):**

- **320/320 documents `ready`, 0 failed** (311 genuinely ingested + 9 dedup
  reuses of the byte-identical fixtures — exactly the corpus manifest's 9
  fixture/EDGAR twin accessions, AAPL/AMD/IBM × 3 years; see the report's
  `ingestion_note`); wall clock 2688 s, upload phase 56 s.
- Cheap probes: **12,566 hits, 0 blocked** — healthz p50/p95/max = 15/47/656 ms
  (n=4189), list = 62/187/656 ms (n=4189), jobs = 32/125/688 ms (n=4188).
- Query probes: **n=278, 275 answered with citations, 0 abstentions, 3 failed**
  — p50 8.58 s / **p95 11.41 s** (client view), i.e. under-load p95 ≈ the idle
  p95 (12.48 s). Upload latency (accepted, n=320): p50 1.30 s / **p95 2.45 s** /
  max 4.97 s.
- **4 blocked query probes (1.4%), all in the first ~4 minutes** (cold start +
  peak embed contention): two queries COMPLETED server-side at 39.2/40.2 s but
  exceeded the probe's then-30 s transport ceiling (client ReadTimeout), one
  completed at 23.7 s (over the provisional 20 s budget), one returned the
  designed 503 provider-error surface at 19.7 s. Server-side p50/p95/max =
  8.58/11.58/40.16 s over 279 requests (the 278 run probes + 1 manual
  pre-check query issued before the run); after warm-up the max was 13.2 s
  (262 queries). The query path was never structurally starved.
- Instrument fixes landed from this run's findings: the probe transport
  ceiling is now budget + 30 s (measure the true tail instead of cutting it
  off), and reports persist `blocked_records` so the evidence is
  self-contained. This run's four events are recorded in the committed
  report's `server_side_tail_analysis` (captured from the api logs with
  request ids before teardown).

Committed evidence: `eval/ac1-bulk-ingest-report.json` — ids + stats (AC-9:
no document text or prompts; the one question string it carries is the
approved public dataset item `ans-aapl-fy24-segments`, already committed
verbatim in `dataset-v1.json`). Raw per-probe records stay git-ignored with
the corpus. The NFR-5 latency targets derived from these measurements
(query p95 ≤ 15 s, upload p95 ≤ 3 s): README "Latency targets (NFR-5)".

## Acceptance run (ticket 16, 2026-11-27)

The official acceptance run re-verifying AC-2 (leak gate) and AC-6
(comparability) at the final ticket-16 code commit, after the two-axis
review fixes: **`eval-v1-17d90a1f-bd56144f-20261127T221250Z` — PASS**
(882.55 s), git `17d90a1f` **clean** (`git_dirty: false`), real providers
(`qwen2.5:7b-instruct` generation AND judge, `nomic-embed-text`), reranker
off, `top_k=8`, 8192 serving context, dataset v1 over the frozen 323-document
corpus:

| Metric | Value |
| ------ | ----- |
| `acl_leak_rate` (hard gate) | **0.0** |
| `retrieval_hit_rate@8` | 0.941 |
| `citation_accuracy` | 0.500 |
| `abstention_correctness` | 0.679 |
| `abstention_rate` (tracked) | 0.566 (answerable 0.412, acl_negative 0.778, unanswerable 0.900) |
| `faithfulness` (tracked) | 0.783 (23 judged) |

Zero gate violations, zero threshold violations — all approved floors hold.
Dataset SHA-256, manifest SHA-256, and config hash (`bd56144f`) are
byte-identical to the ticket-13 run and the ticket-15 OFF run (verified
programmatically against the committed reports), so the three runs are
comparable. Recording verified in ClickHouse: 53 run items, per-item scores
on the app's own query traces, exactly one run-level score per metric (6).
Report: `eval/runs/eval-v1-17d90a1f-bd56144f-20261127T221250Z.json`;
[Langfuse run](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-17d90a1f-bd56144f-20261127T221250Z).
The full criterion-by-criterion evidence map: [`ACCEPTANCE.md`](../ACCEPTANCE.md).

## Approval (human gate)

**Status: APPROVED — 2026-11-27, by the user (project owner).**

Scope of approval:

- **Corpus freeze** — `corpus-manifest.json`, 323 documents, SHA-256
  `2556cce2a40beb51169e21209250d331d5f10148552089d3d06b6181c970373e`.
- **Gold dataset v1** — `dataset-v1.json`, 53 items (34 answerable /
  9 acl_negative / 10 unanswerable), SHA-256
  `32ac8ca32f345691a1cb89c3dc5922601e2fc9434e0a78c4279a8e1852709517`.
- **Verification evidence** — `eval/verification-report.json`: full
  323-document scan, 0 violations, pinning the exact bytes above.

The freeze and dataset were agent-drafted and programmatically verified, then
reviewed and approved by the user on 2026-11-27. Downstream tickets (12 eval
runner, 14 demo) may consume them. The dataset is immutable: any edit requires
a new `dataset_version` and a fresh approval.
