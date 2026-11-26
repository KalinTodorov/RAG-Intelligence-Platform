"""Demo identity: two tenants and five personas with fixed UUIDs.

Shared by the seed script, mint-token CLI, tests, eval items, and the demo
walkthrough so every surface refers to the same principals. Personas are JWT
claim sets, not database rows — the schema has no users table (verification
only, no IdP).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID


@dataclass(frozen=True)
class Persona:
    key: str
    label: str
    sub: str
    tenant_id: UUID
    groups: tuple[str, ...]
    role: str


TENANT_A_ID = UUID("11111111-1111-4111-8111-111111111111")
TENANT_B_ID = UUID("22222222-2222-4222-8222-222222222222")
TENANT_A_NAME = "Alpha Capital"
TENANT_B_NAME = "Beta Partners"

# The demo's restricted documents allow exactly this principal; the insider
# persona is in the group, the outsider (and everyone else) is not.
DEMO_RESTRICTED_PRINCIPALS = ["group:deal-confidential"]

PERSONAS: dict[str, Persona] = {
    persona.key: persona
    for persona in (
        Persona("admin-a", "Tenant A admin", "admin-a", TENANT_A_ID, ("deal-team",), "admin"),
        Persona("member-a", "Tenant A member", "member-a", TENANT_A_ID, ("research",), "member"),
        Persona(
            "insider",
            "Restricted-file insider",
            "insider",
            TENANT_A_ID,
            ("research", "deal-confidential"),
            "member",
        ),
        Persona(
            "outsider", "Restricted-file outsider", "outsider", TENANT_A_ID, ("research",), "member"
        ),
        Persona("user-b", "Tenant B user", "user-b", TENANT_B_ID, ("research",), "member"),
    )
}


def persona_claims(persona_key: str, *, ttl_hours: float = 12.0) -> dict[str, object]:
    """The JWT claim set for a seeded persona — one shape shared by the mint
    CLI and the host-side proof scripts (signing stays with the caller)."""
    persona = PERSONAS[persona_key]
    return {
        "sub": persona.sub,
        "tenant_id": str(persona.tenant_id),
        "groups": list(persona.groups),
        "role": persona.role,
        "exp": datetime.now(UTC) + timedelta(hours=ttl_hours),
    }
