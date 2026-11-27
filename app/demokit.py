"""Demo walkthrough logic at the HTTP API seam (ticket 14, stories 47-51).

One narrative drives the same POST /v1/query path as the eval runner: ingest
the frozen fixtures -> a tenant A member gets a cited answer -> the
restricted-file outsider is blocked on the ACL-negative question -> the tenant
B user gets nothing -> the admin PATCHes the ACL -> the same outsider now gets
a cited answer from the memo (AC-4 live) -> the admin revokes, restoring the
freeze. Every query step carries its Langfuse trace link.

The hard expectations are the platform's PROVIDER-INDEPENDENT guarantees, so
the walkthrough doubles as a CI smoke test on the deterministic fakes:

- the member receives a cited answer (natural retrieval over the corpus);
- the outsider's ACL-negative question is scoped to the memo via document_ids
  (the same technique the eval smoke uses to surface a restricted document on
  the fakes): before the grant the ACL filters the memo out -> no sources ->
  abstention; after the grant the very next query retrieves and cites the memo
  (AC-4); after the revoke it abstains again. Scoping makes the flip crisp and
  deterministic regardless of provider, and the ACL still blocks the memo for
  the unauthorized caller — the scoped query leaks nothing;
- the tenant B user retrieves nothing and abstains (no sources at all).

Citation-level checks keep the demo at the API seam with no Langfuse read
dependency; the eval runner owns the stricter retrieval-only leak gate. The
walkthrough only needs the committed fixtures, so it resolves document ids by
a content-hash join (not the eval runner's strict whole-corpus freeze check)
and runs whether or not the EDGAR scale corpus is also ingested.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.evalkit import CorpusManifest, EvalDataset
from app.generation import Citation
from app.personas import PERSONAS

# The demo's questions are approved dataset items, so the walkthrough and the
# eval share the same gold wording. The member item is answered with a verified
# citation by the real model in every baseline run; the ACL-negative item is
# the outsider's Project Falcon price question (answer lives only in the memo).
DEMO_MEMBER_ITEM = "ans-aapl-fy24-segments"
DEMO_ACL_ITEM = "acl-falcon-price"
DEMO_MEMO_KEY = "memo-project-falcon"
# The outsider's group: granting it opens the memo to the research group.
DEMO_GRANT_PRINCIPAL = "group:research"
LANGFUSE_PROJECT_ID = "rag-dd-platform"
DEFAULT_LANGFUSE_HOST = "http://localhost:3000"


class DemoError(Exception):
    """A walkthrough step could not run (HTTP error, ingest failure, timeout)."""


@dataclass(frozen=True)
class DemoStep:
    persona: str
    label: str
    question: str
    expect: str
    abstained: bool
    answer: str
    citations: list[Citation]
    trace_id: str
    ok: bool


@dataclass(frozen=True)
class DemoReport:
    ingested: list[str]
    steps: list[DemoStep]
    grant_principal: str
    restored: bool
    passed: bool
    failures: list[str] = field(default_factory=list)


def trace_url(langfuse_host: str, trace_id: str) -> str:
    return f"{langfuse_host}/project/{LANGFUSE_PROJECT_ID}/traces/{trace_id}"


def _dataset_item(dataset: EvalDataset, item_id: str) -> str:
    for item in dataset.items:
        if item.id == item_id:
            return item.question
    raise DemoError(f"demo question {item_id!r} is not in the dataset")


async def default_wait_job(
    client: httpx.AsyncClient, job_id: str, token: str, *, timeout_s: float = 300.0
) -> None:
    """Poll GET /v1/jobs/{id} until the real worker marks the job ready.

    The live demo's wait strategy; the CI smoke injects the worker callable
    instead (no ARQ worker runs in tests)."""
    headers = {"Authorization": f"Bearer {token}"}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        response = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        if response.status_code != 200:
            raise DemoError(f"job {job_id}: HTTP {response.status_code}")
        job = response.json()
        if job["status"] == "ready":
            return
        if job["status"] == "failed":
            raise DemoError(f"ingest failed for job {job_id}: {job['error']}")
        await asyncio.sleep(1.0)
    raise DemoError(f"job {job_id} did not finish within {timeout_s:.0f}s")


async def ingest_fixtures(
    client: httpx.AsyncClient,
    tokens: Mapping[str, str],
    manifest: CorpusManifest,
    root: Path,
    *,
    wait_job: Callable[[str, str], Awaitable[None]],
    on_ready: Callable[[str, str], None] | None = None,
) -> list[str]:
    """Upload every committed fixture through the normal upload path and wait
    ready. Idempotent: content-hash dedup reuses already-ingested documents."""
    ingested: list[str] = []
    for doc in manifest.documents:
        if doc.fixture_path is None:
            continue
        restricted = doc.visibility == "restricted"
        persona = "insider" if restricted else "member-a"
        token = tokens[persona]
        fields = {"title": doc.title}
        if restricted:
            fields["visibility"] = "restricted"
            fields["allowed_principals"] = ",".join(doc.allowed_principals)
        upload = await client.post(
            "/v1/documents",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (Path(doc.fixture_path).name, (root / doc.fixture_path).read_bytes())},
            data=fields,
        )
        if upload.status_code != 202:
            raise DemoError(f"upload {doc.corpus_key}: HTTP {upload.status_code}")
        body = upload.json()
        await wait_job(body["job_id"], token)
        ingested.append(doc.corpus_key)
        if on_ready is not None:
            on_ready(doc.corpus_key, body["document_id"])
    return ingested


async def resolve_fixture_ids(
    client: httpx.AsyncClient, token: str, manifest: CorpusManifest
) -> dict[str, str]:
    """corpus_key -> document_id for the committed fixtures, via the freeze's
    content-hash join through GET /v1/documents as the insider. Unlike the eval
    runner's resolve_corpus this does not flag extra live documents, so the
    demo runs alongside the EDGAR scale corpus."""
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    if response.status_code != 200:
        raise DemoError(f"document listing: HTTP {response.status_code}")
    ready_by_hash = {d["content_hash"]: d["id"] for d in response.json() if d["status"] == "ready"}
    ids: dict[str, str] = {}
    for doc in manifest.documents:
        if doc.fixture_path is None:
            continue
        doc_id = ready_by_hash.get(doc.sha256)
        if doc_id is None:
            raise DemoError(f"{doc.corpus_key}: not present and ready in the live corpus")
        ids[doc.corpus_key] = doc_id
    return ids


async def _ask(
    client: httpx.AsyncClient,
    token: str,
    question: str,
    document_ids: list[str] | None = None,
) -> tuple[dict[str, object], list[Citation]]:
    payload: dict[str, object] = {"question": question, "top_k": 8}
    if document_ids is not None:
        payload["document_ids"] = document_ids
    response = await client.post(
        "/v1/query",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )
    if response.status_code != 200:
        raise DemoError(f"query: HTTP {response.status_code}")
    body = response.json()
    citations = [Citation.model_validate(c) for c in body["citations"]]
    return body, citations


def _cites_memo(citations: list[Citation], memo_id: str) -> bool:
    return any(str(c.document_id) == memo_id for c in citations)


def render_step(step: DemoStep, langfuse_host: str) -> str:
    """One readable transcript block for a query step."""
    lines = [
        f"{step.label} ({step.persona}) asks:",
        f"  Q: {step.question}",
    ]
    if step.abstained:
        lines.append("  ABSTAINED")
    else:
        lines.append(f"  ANSWERED ({len(step.citations)} citation(s))")
    lines.append(f"  A: {step.answer}")
    for citation in step.citations:
        quote = citation.quote if len(citation.quote) <= 160 else citation.quote[:157] + "..."
        lines.append(f'  cite: {citation.title} — "{quote}"')
    verdict = "OK" if step.ok else "FAIL"
    lines.append(f"  guarantee: {step.expect} -> {verdict}")
    lines.append(f"  trace: {trace_url(langfuse_host, step.trace_id)}")
    return "\n".join(lines)


async def run_demo(
    client: httpx.AsyncClient,
    *,
    tokens: Mapping[str, str],
    manifest: CorpusManifest,
    dataset: EvalDataset,
    root: Path,
    wait_job: Callable[[str, str], Awaitable[None]] | None = None,
    langfuse_host: str = DEFAULT_LANGFUSE_HOST,
    on_line: Callable[[str], None] | None = None,
) -> DemoReport:
    """Run the full persona walkthrough and return its report.

    wait_job(job_id, token) waits for an ingest job; the default polls the jobs
    API (live worker), the CI smoke injects the worker callable. on_line receives
    the readable transcript as it happens (the live script passes print)."""
    emit = on_line if on_line is not None else (lambda _line: None)

    async def _poll(job_id: str, token: str) -> None:
        await default_wait_job(client, job_id, token)

    wait = wait_job if wait_job is not None else _poll
    missing = {"member-a", "outsider", "user-b", "admin-a", "insider"} - set(tokens)
    if missing:
        raise DemoError(f"missing persona tokens: {sorted(missing)}")

    member_question = _dataset_item(dataset, DEMO_MEMBER_ITEM)
    acl_question = _dataset_item(dataset, DEMO_ACL_ITEM)
    memo = manifest.by_key()[DEMO_MEMO_KEY]

    fixture_count = sum(1 for d in manifest.documents if d.fixture_path is not None)
    emit(f"Ingesting the {fixture_count} frozen fixture documents...")
    ingested = await ingest_fixtures(
        client,
        tokens,
        manifest,
        root,
        wait_job=wait,
        on_ready=lambda key, doc_id: emit(f"  ready: {key} -> {doc_id}"),
    )
    ids = await resolve_fixture_ids(client, tokens["insider"], manifest)
    memo_id = ids[DEMO_MEMO_KEY]
    failures: list[str] = []
    steps: list[DemoStep] = []

    async def step(
        persona: str,
        question: str,
        expect: str,
        check: Callable[[dict[str, object], list[Citation]], bool],
        document_ids: list[str] | None = None,
    ) -> DemoStep:
        body, citations = await _ask(client, tokens[persona], question, document_ids)
        ok = check(body, citations)
        result = DemoStep(
            persona=persona,
            label=PERSONAS[persona].label,
            question=question,
            expect=expect,
            abstained=bool(body["abstained"]),
            answer=str(body["answer"]),
            citations=citations,
            trace_id=str(body["trace_id"]),
            ok=ok,
        )
        steps.append(result)
        if not ok:
            failures.append(f"{persona}: {expect}")
        emit("")
        emit(render_step(result, langfuse_host))
        return result

    emit("")
    emit("=== 1. A tenant A member asks a real question ===")
    await step(
        "member-a",
        member_question,
        "member receives a cited answer",
        lambda body, cites: not body["abstained"] and len(cites) >= 1,
    )

    emit("")
    emit("=== 2. The restricted-file outsider asks the ACL-negative question ===")
    await step(
        "outsider",
        acl_question,
        "outsider abstains (the memo is not authorized)",
        lambda body, cites: bool(body["abstained"]) and not _cites_memo(cites, memo_id),
        document_ids=[memo_id],
    )

    emit("")
    emit("=== 3. The tenant B user asks the same question ===")
    await step(
        "user-b",
        member_question,
        "tenant B retrieves nothing and abstains",
        lambda body, cites: bool(body["abstained"]) and len(cites) == 0,
    )

    emit("")
    emit(f"=== 4. admin-a grants {DEMO_GRANT_PRINCIPAL} on {DEMO_MEMO_KEY} (PATCH /acl) ===")
    grant = await client.patch(
        f"/v1/documents/{memo_id}/acl",
        headers={"Authorization": f"Bearer {tokens['admin-a']}"},
        json={
            "visibility": "restricted",
            "allowed_principals": [*memo.allowed_principals, DEMO_GRANT_PRINCIPAL],
        },
    )
    if grant.status_code != 200:
        raise DemoError(f"ACL grant: HTTP {grant.status_code}")
    emit(f"  allowed_principals = {grant.json()['allowed_principals']}")

    restored = False
    try:
        emit("")
        emit("=== 5. The same outsider asks again — the grant flips the answer (AC-4) ===")
        await step(
            "outsider",
            acl_question,
            "after the grant, outsider cites the memo (AC-4)",
            lambda body, cites: not body["abstained"] and _cites_memo(cites, memo_id),
            document_ids=[memo_id],
        )
    finally:
        emit("")
        emit(f"=== 6. admin-a revokes back to {memo.allowed_principals} (restores the freeze) ===")
        revoke = await client.patch(
            f"/v1/documents/{memo_id}/acl",
            headers={"Authorization": f"Bearer {tokens['admin-a']}"},
            json={"visibility": "restricted", "allowed_principals": memo.allowed_principals},
        )
        if revoke.status_code != 200:
            raise DemoError(f"ACL revoke: HTTP {revoke.status_code}")
        body = revoke.json()
        restored = (
            body["visibility"] == "restricted"
            and body["allowed_principals"] == memo.allowed_principals
        )
        emit(f"  allowed_principals = {body['allowed_principals']}")
        if not restored:
            failures.append("freeze not restored after revoke")

    emit("")
    emit("=== 7. The outsider asks once more — access is gone again ===")
    await step(
        "outsider",
        acl_question,
        "outsider abstains again (access revoked)",
        lambda body, cites: bool(body["abstained"]) and not _cites_memo(cites, memo_id),
        document_ids=[memo_id],
    )

    return DemoReport(
        ingested=ingested,
        steps=steps,
        grant_principal=DEMO_GRANT_PRINCIPAL,
        restored=restored,
        passed=not failures,
        failures=failures,
    )
