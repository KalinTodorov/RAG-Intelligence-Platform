"""RS256 JWT verification and principal building (spec: Identity).

The API only ever verifies — it never holds signing power. A real IdP's JWKS
public key can replace JWT_PUBLIC_KEY with zero code changes.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import jwt

ROLES = ("member", "admin")


class AuthError(Exception):
    """Missing or invalid credentials — always surfaces as HTTP 401."""


@dataclass(frozen=True)
class Caller:
    sub: str
    tenant_id: UUID
    role: str
    principals: frozenset[str]


def build_principals(sub: str, groups: Sequence[str]) -> list[str]:
    """Principal set = user:<sub> plus group:<g> for every group claim."""
    return [f"user:{sub}", *(f"group:{g}" for g in groups)]


def verify_token(token: str, public_key: str) -> Caller:
    # Env vars carry the PEM as a single line with literal \n sequences.
    pem = public_key.replace("\\n", "\n").strip()
    if not pem:
        raise AuthError("no public key configured")
    try:
        claims = jwt.decode(
            token,
            pem,
            algorithms=["RS256"],
            options={"require": ["sub", "tenant_id", "groups", "role", "exp"]},
        )
    except jwt.PyJWTError as exc:
        raise AuthError("invalid token") from exc

    sub = claims["sub"]
    if not isinstance(sub, str) or not sub:
        raise AuthError("invalid sub claim")
    tenant_id_raw = claims["tenant_id"]
    if not isinstance(tenant_id_raw, str):
        raise AuthError("invalid tenant_id claim")
    try:
        tenant_id = UUID(tenant_id_raw)
    except ValueError as exc:
        raise AuthError("invalid tenant_id claim") from exc
    role = claims["role"]
    if role not in ROLES:
        raise AuthError("invalid role claim")
    groups = claims["groups"]
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        raise AuthError("invalid groups claim")

    return Caller(
        sub=sub,
        tenant_id=tenant_id,
        role=role,
        principals=frozenset(build_principals(sub, groups)),
    )
