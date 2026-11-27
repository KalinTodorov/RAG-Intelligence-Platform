"""Scratch (ticket 12 baseline prep): remove leftover proof artifacts from the
live dev database so the corpus matches the freeze exactly.

These are regenerable one-off documents from earlier tickets' live proofs
(03 smoke, 08 ACL proof, 09 tracing proof) — NOT part of the frozen corpus.
Chunks and ingestion jobs cascade on document delete. S3 objects are left
alone (harmless orphans; the store is content-addressed per document id).

Dry-run by default; --apply executes the deletes.
"""

import asyncio
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.evalkit import CorpusManifest

MANIFEST = CorpusManifest.model_validate_json(
    Path("eval/corpus-manifest.json").read_text(encoding="utf-8")
)


async def main() -> None:
    apply = "--apply" in sys.argv
    settings = Settings()
    frozen = {d.sha256 for d in MANIFEST.documents}
    engine = create_async_engine(settings.migration_database_url or settings.database_url)
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text("select id, tenant_id, title, content_hash from documents order by created_at")
            )
        ).all()
        targets = [r for r in rows if r[3] not in frozen]
        print(f"{'APPLY' if apply else 'DRY RUN'}: {len(targets)} documents outside the freeze")
        for r in targets:
            print(f"  {r[0]} tenant={str(r[1])[:8]} title={r[2]!r}")
        if apply and targets:
            ids = [str(r[0]) for r in targets]
            result = await conn.execute(
                text("delete from documents where id = any(:ids)"), {"ids": ids}
            )
            print(f"deleted {result.rowcount} documents (chunks + jobs cascaded)")
    await engine.dispose()


asyncio.run(main())
