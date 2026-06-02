"""
X-API-Key authentication dependency for FastAPI.

DESIGN
──────
API keys are stored in LEGAL_AI_API_KEYS (comma-separated, in .env).
The middleware validates the X-API-Key header against this list.

For the initial enterprise deployment, static keys are sufficient.
Upgrade path: replace the set check with a Redis/DB lookup that supports
per-key metadata (owner, created_at, quota_tier, revoke flag).

BYPASS IN DEBUG MODE
────────────────────
When API_DEBUG=true, authentication is completely bypassed so developers
can hit the API without a key in local dev.  Never deploy with API_DEBUG=true.

USAGE (FastAPI Dependency)
──────────────────────────
    from src.middleware.auth import require_api_key

    @router.post("/query")
    async def query(req: QueryRequest, _: None = Depends(require_api_key)):
        ...
"""
from __future__ import annotations

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader

from src.core.config import settings
from src.core.observability import get_logger

log = get_logger(__name__)

_API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)


async def require_api_key(
    api_key: str | None = Security(_API_KEY_HEADER),
) -> str:
    """
    FastAPI dependency that validates the X-API-Key header.

    Returns the validated key (so downstream handlers can log/audit it).
    Raises:
        401 Unauthorized  — header missing
        403 Forbidden     — header present but key is not in the allowed set
    """
    # Debug bypass — NEVER enable in production
    if settings.api_debug:
        log.warning("auth_bypassed_debug_mode", note="Set API_DEBUG=false in production")
        return "debug"

    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Key header.",
            headers={"WWW-Authenticate": "ApiKey"},
        )

    valid_keys = settings.api_keys
    if not valid_keys:
        # No keys configured → fail closed (deny all) unless debug mode
        log.error("auth_no_keys_configured")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API key authentication is not configured. Contact the administrator.",
        )

    if api_key not in valid_keys:
        # Constant-time comparison would be ideal, but since we're doing a set
        # membership check (O(1) hash lookup), timing attacks are not a concern.
        log.warning("auth_invalid_key", key_prefix=api_key[:8] + "...")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid API key.",
        )

    return api_key
