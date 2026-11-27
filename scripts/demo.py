"""The whole story in one command (ticket 14, stories 47-51).

Drives the HTTP API seam over the committed fixture documents and prints a
readable persona transcript: ingest the frozen fixtures -> a tenant A member
gets a cited answer -> the restricted-file outsider abstains on the
ACL-negative question -> the tenant B user gets nothing -> the admin PATCHes
the ACL -> the same outsider now gets a cited answer from the memo (AC-4 live)
-> the admin revokes, restoring the freeze -> every step's Langfuse trace link.

The same walkthrough is the CI end-to-end smoke test (tests/test_demo.py, on
the deterministic fakes); this script wires it to the running compose stack
with the real local models. No new dependencies — httpx is already in the stack.

Prerequisites: docker compose up (healthy), identity setup (scripts/setup_keys.py,
scripts/seed.py), models pulled. The fixtures are ingested by the script itself
(idempotent); the EDGAR scale corpus is NOT required. Works offline once the
models are pulled; no paid services anywhere in the path.

Usage:
    uv run python scripts/demo.py
"""

import asyncio
import sys
from pathlib import Path

import httpx
import jwt

from app.config import Settings
from app.demokit import DemoReport, run_demo, trace_url
from app.evalkit import CorpusManifest, EvalDataset
from app.personas import PERSONAS, persona_claims

ROOT = Path(__file__).resolve().parents[1]
API = "http://localhost:8000"


def mint_tokens() -> dict[str, str]:
    key_path = Path("keys/jwt_private.pem")
    if not key_path.exists():
        sys.exit("error: run scripts/setup_keys.py first (no demo private key)")
    pem = key_path.read_text(encoding="utf-8")
    return {
        key: jwt.encode(persona_claims(key, ttl_hours=1), pem, algorithm="RS256")
        for key in PERSONAS
    }


def print_summary(report: DemoReport, langfuse_host: str) -> None:
    print("\n" + "=" * 72)
    print(f"{'PASS' if report.passed else 'FAIL'} — demo walkthrough ({len(report.steps)} steps)")
    print(f"  fixtures ingested: {len(report.ingested)}")
    print(f"  grant principal:   {report.grant_principal}")
    print(f"  freeze restored:   {report.restored}")
    for failure in report.failures:
        print(f"  FAILED: {failure}")
    print("\n  Langfuse trace links (open http://localhost:3000, demo@rag-dd.local):")
    for step in report.steps:
        print(f"    {step.persona:9s} {trace_url(langfuse_host, step.trace_id)}")
    print("=" * 72)


async def main() -> int:
    settings = Settings()
    langfuse_host = settings.langfuse_host
    manifest = CorpusManifest.model_validate_json(
        (ROOT / "eval" / "corpus-manifest.json").read_text(encoding="utf-8")
    )
    dataset = EvalDataset.model_validate_json(
        (ROOT / "eval" / "dataset-v1.json").read_text(encoding="utf-8")
    )
    tokens = mint_tokens()

    print("rag-dd-platform demo — the security story in one command")
    print(f"API {API} | Langfuse {langfuse_host}\n")
    async with httpx.AsyncClient(base_url=API, timeout=600.0) as client:
        ready = await client.get("/readyz")
        if ready.status_code != 200:
            sys.exit(f"error: API not ready ({ready.status_code}) — is the compose stack up?")
        report = await run_demo(
            client,
            tokens=tokens,
            manifest=manifest,
            dataset=dataset,
            root=ROOT,
            langfuse_host=langfuse_host,
            on_line=print,
        )
    print_summary(report, langfuse_host)
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
