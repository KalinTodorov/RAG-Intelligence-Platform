"""Ingest the committed fixture documents through the normal upload path.

The freeze includes 9 filing fixtures (byte-identical to their EDGAR twins,
so content-hash dedup makes their upload a no-op once bulk_ingest.py has run)
and 3 synthetic restricted memos that exist ONLY as fixtures — this script
is how the memos reach the live corpus. Idempotent: re-running reuses the
existing documents and never touches their ACLs.

Prerequisites: docker compose up (healthy), identity setup, models pulled.
Usage:
    uv run python scripts/ingest_fixtures.py [--api http://localhost:8000]
"""

import argparse
import sys
import time
from pathlib import Path

import httpx
import jwt

from app.evalkit import CorpusManifest
from app.personas import persona_claims

ROOT = Path(__file__).resolve().parents[1]


def mint(key: str, pem: str) -> str:
    return jwt.encode(persona_claims(key, ttl_hours=1), pem, algorithm="RS256")


def wait_ready(client: httpx.Client, api: str, job_id: str, headers: dict[str, str]) -> None:
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        job = client.get(f"{api}/v1/jobs/{job_id}", headers=headers).json()
        if job["status"] == "ready":
            return
        if job["status"] == "failed":
            sys.exit(f"error: ingest failed: {job['error']}")
        time.sleep(2)
    sys.exit(f"error: job {job_id} did not finish within 300 s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://localhost:8000")
    args = parser.parse_args()
    api = args.api
    key_path = Path("keys/jwt_private.pem")
    if not key_path.exists():
        sys.exit("error: run scripts/setup_keys.py first (no demo private key)")
    pem = key_path.read_text(encoding="utf-8")
    manifest = CorpusManifest.model_validate_json(
        (ROOT / "eval" / "corpus-manifest.json").read_text(encoding="utf-8")
    )
    tokens = {"member-a": mint("member-a", pem), "insider": mint("insider", pem)}

    with httpx.Client(timeout=300) as client:
        for doc in manifest.documents:
            if doc.fixture_path is None:
                continue
            restricted = doc.visibility == "restricted"
            headers = {"Authorization": f"Bearer {tokens['insider' if restricted else 'member-a']}"}
            fields = {"title": doc.title}
            if restricted:
                fields["visibility"] = "restricted"
                fields["allowed_principals"] = ",".join(doc.allowed_principals)
            upload = client.post(
                f"{api}/v1/documents",
                headers=headers,
                files={
                    "file": (Path(doc.fixture_path).name, (ROOT / doc.fixture_path).read_bytes())
                },
                data=fields,
            )
            upload.raise_for_status()
            body = upload.json()
            wait_ready(client, api, body["job_id"], headers)
            print(f"ready: {doc.corpus_key} -> {body['document_id']} ({doc.visibility})")
    print("OK — every committed fixture document is ingested and ready")


if __name__ == "__main__":
    main()
