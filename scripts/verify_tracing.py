"""Live tracing proof against the running compose stack (local only, never CI).

Uploads a unique memo, waits for the REAL worker (Ollama embeddings), asks a
question, then fetches both traces — the query's and the ingest job's — from
the Langfuse API by the exact trace_id the app returned, and checks the
FR-17/FR-18 spans are present. This is the acceptance evidence that response
trace ids link straight to real traces.

Prerequisites: docker compose up (healthy), identity setup (scripts/setup_keys.py,
scripts/seed.py), models pulled. Usage:

    uv run python scripts/verify_tracing.py
"""

import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import jwt

from app.personas import PERSONAS

API = "http://localhost:8000"
LANGFUSE = "http://localhost:3000"
PROJECT_ID = "rag-dd-platform"
PUBLIC_KEY = "pk-lf-local-dev"
SECRET_KEY = "sk-lf-local-dev"  # noqa: S105 - local-demo key, matches compose provisioning

QUERY_SPANS = {"auth", "retrieve_dense", "retrieve_keyword", "fuse", "generate", "verify"}
INGEST_SPANS = {"parse", "chunk", "embed", "upsert"}


def mint_member_token() -> str:
    key_path = Path("keys/jwt_private.pem")
    if not key_path.exists():
        sys.exit("error: run scripts/setup_keys.py first (no demo private key)")
    persona = PERSONAS["member-a"]
    claims = {
        "sub": persona.sub,
        "tenant_id": str(persona.tenant_id),
        "groups": list(persona.groups),
        "role": persona.role,
        "exp": datetime.now(UTC) + timedelta(hours=1),
    }
    return jwt.encode(claims, key_path.read_text(encoding="utf-8"), algorithm="RS256")


def wait_for_job(client: httpx.Client, job_id: str, headers: dict[str, str]) -> dict:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        job = client.get(f"{API}/v1/jobs/{job_id}", headers=headers).json()
        if job["status"] in ("ready", "failed"):
            return job
        time.sleep(2)
    sys.exit(f"error: job {job_id} did not finish within 180 s")


def fetch_trace(trace_id: str, required: set[str], label: str) -> dict:
    """Langfuse ingestion is async (worker → ClickHouse) and observations arrive
    in batches: poll until the trace is visible WITH all required spans."""
    deadline = time.monotonic() + 90
    names: set[str] = set()
    while time.monotonic() < deadline:
        response = httpx.get(
            f"{LANGFUSE}/api/public/traces/{trace_id}",
            auth=(PUBLIC_KEY, SECRET_KEY),
            timeout=10,
        )
        if response.status_code == 200:
            trace = response.json()
            names = {observation["name"] for observation in trace.get("observations", [])}
            if required <= names:
                print(f"  {label} spans OK: {sorted(required)}")
                return trace
        time.sleep(2)
    sys.exit(
        f"error: {label} trace {trace_id} missing spans {sorted(required - names)} "
        f"(has {sorted(names)})"
    )


def main() -> None:
    token = mint_member_token()
    headers = {"Authorization": f"Bearer {token}"}
    marker = uuid4().hex[:8]
    content = (
        f"The tracing verification memo ({marker}) states revenue of 123456 dollars "
        "for the check period.\n"
    ).encode()
    with httpx.Client(timeout=300) as client:
        upload = client.post(
            f"{API}/v1/documents",
            headers=headers,
            files={"file": (f"tracing-check-{marker}.txt", content)},
            data={"title": f"Tracing verification memo {marker}"},
        )
        upload.raise_for_status()
        job_id = upload.json()["job_id"]
        print(f"uploaded document {upload.json()['document_id']}, job {job_id}")
        job = wait_for_job(client, job_id, headers)
        if job["status"] != "ready":
            sys.exit(f"error: ingest failed: {job['error']}")
        job_trace_id = job["trace_id"]
        print(f"ingest ready; job trace_id = {job_trace_id}")

        query = client.post(
            f"{API}/v1/query",
            headers=headers,
            json={"question": "What revenue does the tracing verification memo state?"},
        )
        query.raise_for_status()
        body = query.json()
        query_trace_id = body["trace_id"]
        print(f"query answered (abstained={body['abstained']}); trace_id = {query_trace_id}")
        if body["abstained"]:
            sys.exit("error: query abstained — cannot prove generate/verify spans")

    print("fetching traces from Langfuse by the exact returned ids...")
    fetch_trace(query_trace_id, QUERY_SPANS, "query (FR-17)")
    fetch_trace(job_trace_id, INGEST_SPANS, "ingest (FR-18)")
    print("\nOK — both trace ids resolve to real Langfuse traces with all required spans:")
    print(f"  query:  {LANGFUSE}/project/{PROJECT_ID}/traces/{query_trace_id}")
    print(f"  ingest: {LANGFUSE}/project/{PROJECT_ID}/traces/{job_trace_id}")


if __name__ == "__main__":
    main()
