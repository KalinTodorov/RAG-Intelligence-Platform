"""Seam 3: the ACL predicate builder is a pure function (no I/O).

Its output is a SQL expression, so these tests compile it and check the
spec-mandated shape (Access control layer 1): tenant match AND (visibility =
'tenant' OR allowed_principals overlaps the caller's principals). The
behavioral proof — that the shape actually filters rows — lives in
test_retrieval_acl.py and test_retrieval_properties.py against real Postgres.
"""

import re
from collections.abc import Iterable
from uuid import UUID, uuid4

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.dialects import postgresql

from app.acl import acl_predicate
from app.db.models import Chunk, Document

PRINCIPAL_POOL = ["user:alice", "user:bob", "group:research", "group:deal", "group:exec"]


def compiled(
    model: type[Chunk] | type[Document], tenant_id: UUID, principals: Iterable[str]
) -> str:
    clause = acl_predicate(model, tenant_id, principals)
    return str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def overlap_principals(sql: str) -> set[str]:
    match = re.search(r"allowed_principals && ARRAY\[(.*)\]", sql)
    assert match is not None, sql
    return set(re.findall(r"'([^']*)'", match.group(1)))


def test_predicate_shape_matches_spec_layer_1() -> None:
    tenant_id = uuid4()
    sql = compiled(Chunk, tenant_id, ["user:alice", "group:deal"])
    assert f"chunks.tenant_id = '{tenant_id}'" in sql
    assert "chunks.visibility = 'tenant'" in sql
    assert overlap_principals(sql) == {"user:alice", "group:deal"}
    assert " AND " in sql
    assert " OR " in sql


def test_predicate_targets_the_documents_table_too() -> None:
    tenant_id = uuid4()
    sql = compiled(Document, tenant_id, ["user:alice"])
    assert f"documents.tenant_id = '{tenant_id}'" in sql
    assert "documents.visibility = 'tenant'" in sql
    assert "documents.allowed_principals &&" in sql


@given(
    tenant_id=st.uuids(),
    principals=st.sets(st.sampled_from(PRINCIPAL_POOL), max_size=5),
)
@settings(max_examples=100, deadline=None)
def test_predicate_carries_exactly_the_callers_principals(
    tenant_id: UUID, principals: set[str]
) -> None:
    for model, table in ((Chunk, "chunks"), (Document, "documents")):
        sql = compiled(model, tenant_id, principals)
        assert f"{table}.tenant_id = '{tenant_id}'" in sql
        assert f"{table}.visibility = 'tenant'" in sql
        # No principal missing, none invented.
        assert overlap_principals(sql) == principals
