# solver-cf · app/auth.py · Python 3.14
"""Bearer auth. Constant-time compare; 401 carries no hint about the token."""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, status

from .config import settings


async def require_token(authorization: str | None = Header(default=None)) -> None:
    if not settings.auth_required:
        return
    expected = settings.token or ""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    supplied = authorization[7:].strip()
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad token")
