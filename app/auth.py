"""FastAPI auth dependency: Bearer JWT → verified Caller (401 on any failure)."""

from typing import Annotated

import structlog
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings
from app.security import AuthError, Caller, verify_token

bearer_scheme = HTTPBearer(auto_error=False)


async def get_caller(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> Caller:
    settings: Settings = request.app.state.settings
    if credentials is None:
        raise HTTPException(
            status_code=401, detail="missing bearer token", headers={"WWW-Authenticate": "Bearer"}
        )
    try:
        caller = verify_token(credentials.credentials, settings.jwt_public_key)
    except AuthError as exc:
        raise HTTPException(
            status_code=401, detail="invalid token", headers={"WWW-Authenticate": "Bearer"}
        ) from exc
    structlog.contextvars.bind_contextvars(tenant_id=str(caller.tenant_id))
    # BaseHTTPMiddleware logs in a parent task: contextvars bound here do not
    # propagate back, but the request scope (state) is shared.
    request.state.tenant_id = str(caller.tenant_id)
    return caller
