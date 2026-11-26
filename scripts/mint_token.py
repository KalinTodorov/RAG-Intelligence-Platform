"""Mint a demo JWT for a seeded persona (or explicit claims). Prints only the token.

Usage:
    uv run python scripts/mint_token.py --persona insider
    uv run python scripts/mint_token.py --sub alice --tenant-id <uuid> --groups research deal-team

The private key never leaves this script; the API verifies with JWT_PUBLIC_KEY only.
"""

import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import jwt

from app.personas import PERSONAS


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--persona", choices=sorted(PERSONAS), help="seeded demo persona")
    parser.add_argument("--sub", help="explicit subject (overrides persona)")
    parser.add_argument("--tenant-id", help="explicit tenant UUID")
    parser.add_argument("--groups", nargs="*", default=None, help="explicit group claims")
    parser.add_argument("--role", choices=("member", "admin"), default=None)
    parser.add_argument("--private-key", type=Path, default=Path("keys/jwt_private.pem"))
    parser.add_argument("--ttl-hours", type=float, default=12.0)
    args = parser.parse_args()

    if args.persona is None and args.sub is None:
        parser.error("provide --persona or --sub (with --tenant-id)")
    if args.persona is not None:
        persona = PERSONAS[args.persona]
        sub = args.sub or persona.sub
        tenant_id = args.tenant_id or str(persona.tenant_id)
        groups = args.groups if args.groups is not None else list(persona.groups)
        role = args.role or persona.role
    else:
        if args.tenant_id is None:
            parser.error("--sub requires --tenant-id")
        sub = args.sub
        tenant_id = args.tenant_id
        groups = args.groups or []
        role = args.role or "member"

    try:
        UUID(tenant_id)
    except ValueError:
        print(f"error: tenant-id is not a UUID: {tenant_id}", file=sys.stderr)
        sys.exit(1)
    if not args.private_key.exists():
        print(
            f"error: private key not found at {args.private_key}; run scripts/setup_keys.py first",
            file=sys.stderr,
        )
        sys.exit(1)

    claims = {
        "sub": sub,
        "tenant_id": tenant_id,
        "groups": groups,
        "role": role,
        "exp": datetime.now(UTC) + timedelta(hours=args.ttl_hours),
    }
    token = jwt.encode(claims, args.private_key.read_text(encoding="utf-8"), algorithm="RS256")
    print(token)


if __name__ == "__main__":
    main()
