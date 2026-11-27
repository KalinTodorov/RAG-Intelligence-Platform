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

### Metric definitions (deterministic; the judge adds faithfulness later)

| Metric | Definition | Denominator |
| ------ | ---------- | ----------- |
| `retrieval_hit_rate@k` | a gold document appears among the top-k retrieved documents | answerable items |
| `citation_accuracy` | per item: fraction of citations naming a gold document AND quoting a gold passage — the verifier's whitespace-collapsed, case-sensitive substring rule extended **bidirectionally** (quote within passage OR passage within quote, so a longer verbatim quote containing the gold evidence counts); run value = mean over items with citations | answerable items that returned citations |
| `abstention_correctness` | abstention decision matches the type: answerable → answered, unanswerable/acl_negative → abstained | all items |
| `abstention_rate` | fraction of items that abstained, with a per-type breakdown — **tracked and reported, never gated** (a 7B model required to quote verbatim abstains often; the rate is a monitored signal) | all items |
| `acl_leak_rate` | any retrieved or cited document the caller cannot access — or that is unknown to the freeze (**fail closed**) | all items |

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
  (fake and real runs are never comparable), and `top_k` (the hit-rate cut);
- **dataset SHA-256 + manifest SHA-256** (the exact approved bytes) and `top_k`.

Per-item scores (`retrieval_hit`, `citation_accuracy`, `abstention_correct`,
`abstained`, `acl_leak`) post against the app's own query trace; run-level
metric scores post against the dataset run. Any two runs sharing dataset +
config hashes are comparable. The local report lands in
`eval/runs/<run_name>.json` (ids and scores only — no document text).

Run-level scores go through the **synchronous** score API
(`client.api.score.create(CreateScoreRequest(datasetRunId=...))`), not the
SDK's background `create_score` queue: a trace-less score gives the queue no
delivery confirmation. Note that Langfuse v3's trace-oriented REST read API
never lists trace-less scores — `GET /api/public/scores` returns empty even
though ingestion persisted them. Confirm run-level scores in ClickHouse
(the `scores` table in `langfuse-clickhouse`); an empty REST list is **not**
evidence of a dropped score, and re-posting on that basis creates duplicates.

### Running

```bash
# prerequisites: compose stack healthy, setup_keys.py + seed.py done, models
# pulled, EDGAR corpus ingested (download_edgar.py + bulk_ingest.py)
uv run python scripts/ingest_fixtures.py   # idempotent; brings the 3 restricted memos in
uv run python scripts/run_eval.py          # 53 items, real models, Langfuse run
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
