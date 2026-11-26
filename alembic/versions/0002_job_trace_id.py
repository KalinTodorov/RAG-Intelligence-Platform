"""ingestion_jobs.trace_id: links a job to its Langfuse ingest trace.

Nullable: jobs created before tracing (or never processed) have no trace.
The worker writes the current attempt's trace id when processing starts.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ingestion_jobs", sa.Column("trace_id", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("ingestion_jobs", "trace_id")
