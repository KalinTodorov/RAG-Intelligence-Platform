"""The ACL predicate — layer 1 of the spec's five access-control layers.

Goes INSIDE the WHERE clause (filter before ranking); post-filtering alone is
never acceptable. Shape: tenant match AND (visibility = 'tenant' OR
allowed_principals overlaps the caller's principal array).
"""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import Chunk, Document


def acl_predicate(
    model: type[Document] | type[Chunk], tenant_id: UUID, principals: Iterable[str]
) -> ColumnElement[bool]:
    return and_(
        model.tenant_id == tenant_id,
        or_(
            model.visibility == "tenant",
            model.allowed_principals.overlap(list(principals)),
        ),
    )
