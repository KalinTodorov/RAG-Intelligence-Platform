"""Scratch (ticket 12): read-only check of live documents vs the freeze."""

import asyncio
from collections import Counter

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.evalkit import CorpusManifest


async def main() -> None:
    settings = Settings()
    manifest = CorpusManifest.model_validate_json(
        open("eval/corpus-manifest.json", encoding="utf-8").read()
    )
    hashes = {d.sha256 for d in manifest.documents}
    engine = create_async_engine(settings.migration_database_url or settings.database_url)
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text("select tenant_id, status, content_hash, title from documents order by created_at")
            )
        ).all()
    await engine.dispose()
    print("total docs:", len(rows))
    print("by tenant/status:", Counter((str(r[0])[:8], r[1]) for r in rows))
    extra = [r for r in rows if r[2] not in hashes]
    print("outside freeze:", len(extra))
    for r in extra[:30]:
        print(" ", str(r[0])[:8], r[1], r[3], r[2][:12])


asyncio.run(main())
