"""Seam 3: pure domain functions — principal building and RS256 verification.

No I/O: tokens are minted in-test with a throwaway keypair; the app side only
ever verifies (it never holds signing power).
"""

import base64
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest

from app.security import AuthError, build_principals, verify_token

TENANT_ID = uuid4()


def mint(private_pem: str, **overrides: Any) -> str:
    claims: dict[str, Any] = {
        "sub": "member-a",
        "tenant_id": str(TENANT_ID),
        "groups": ["research"],
        "role": "member",
        "exp": datetime.now(UTC) + timedelta(hours=1),
    }
    claims.update(overrides)
    return jwt.encode(claims, private_pem, algorithm="RS256")


def test_build_principals_is_user_plus_groups() -> None:
    assert build_principals("alice", ["research", "deal-confidential"]) == [
        "user:alice",
        "group:research",
        "group:deal-confidential",
    ]
    assert build_principals("bob", []) == ["user:bob"]


def test_verify_valid_token_builds_caller(jwt_keypair: tuple[str, str]) -> None:
    private_pem, public_pem = jwt_keypair
    token = mint(private_pem, sub="insider", groups=["research", "deal-confidential"], role="admin")
    caller = verify_token(token, public_pem)
    assert caller.sub == "insider"
    assert caller.tenant_id == TENANT_ID
    assert caller.role == "admin"
    assert caller.principals == frozenset(
        {"user:insider", "group:research", "group:deal-confidential"}
    )


def test_verify_accepts_single_line_escaped_pem(jwt_keypair: tuple[str, str]) -> None:
    """Env vars carry the PEM as one line with literal \\n sequences."""
    private_pem, public_pem = jwt_keypair
    caller = verify_token(mint(private_pem), public_pem.replace("\n", "\\n"))
    assert caller.sub == "member-a"


def test_expired_token_rejected(jwt_keypair: tuple[str, str]) -> None:
    private_pem, public_pem = jwt_keypair
    token = mint(private_pem, exp=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(AuthError):
        verify_token(token, public_pem)


def test_wrong_signature_rejected(
    jwt_keypair: tuple[str, str], make_keypair: Callable[[], tuple[str, str]]
) -> None:
    _, public_pem = jwt_keypair
    other_private_pem, _ = make_keypair()
    with pytest.raises(AuthError):
        verify_token(mint(other_private_pem), public_pem)


def test_hs256_algorithm_confusion_rejected(jwt_keypair: tuple[str, str]) -> None:
    """An attacker signing HS256 with the public key as secret must fail.

    PyJWT refuses to mint this, so the attack token is hand-crafted.
    """
    _, public_pem = jwt_keypair

    def b64url(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = b64url(
        json.dumps(
            {
                "sub": "attacker",
                "tenant_id": str(TENANT_ID),
                "groups": [],
                "role": "admin",
                "exp": int((datetime.now(UTC) + timedelta(hours=1)).timestamp()),
            }
        ).encode()
    )
    signature = b64url(
        hmac.new(public_pem.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    )
    with pytest.raises(AuthError):
        verify_token(f"{header}.{payload}.{signature}", public_pem)


@pytest.mark.parametrize("missing", ["sub", "tenant_id", "groups", "role", "exp"])
def test_missing_required_claim_rejected(jwt_keypair: tuple[str, str], missing: str) -> None:
    private_pem, public_pem = jwt_keypair
    claims: dict[str, Any] = {
        "sub": "member-a",
        "tenant_id": str(TENANT_ID),
        "groups": ["research"],
        "role": "member",
        "exp": datetime.now(UTC) + timedelta(hours=1),
    }
    del claims[missing]
    token = jwt.encode(claims, private_pem, algorithm="RS256")
    with pytest.raises(AuthError):
        verify_token(token, public_pem)


@pytest.mark.parametrize(
    "overrides",
    [
        {"role": "superuser"},
        {"tenant_id": "not-a-uuid"},
        {"sub": ""},
        {"groups": "research"},
        {"groups": [1, 2]},
    ],
)
def test_invalid_claim_shape_rejected(
    jwt_keypair: tuple[str, str], overrides: dict[str, Any]
) -> None:
    private_pem, public_pem = jwt_keypair
    with pytest.raises(AuthError):
        verify_token(mint(private_pem, **overrides), public_pem)


def test_garbage_token_rejected(jwt_keypair: tuple[str, str]) -> None:
    _, public_pem = jwt_keypair
    with pytest.raises(AuthError):
        verify_token("not.a.jwt", public_pem)


def test_empty_public_key_fails_closed(jwt_keypair: tuple[str, str]) -> None:
    private_pem, _ = jwt_keypair
    with pytest.raises(AuthError):
        verify_token(mint(private_pem), "")


def test_caller_tenant_id_is_uuid(jwt_keypair: tuple[str, str]) -> None:
    private_pem, public_pem = jwt_keypair
    caller = verify_token(mint(private_pem), public_pem)
    assert isinstance(caller.tenant_id, UUID)
