"""Sync-run state registry: Redis when available, in-memory fallback."""
from __future__ import annotations

import json
from typing import Optional

from src.api.models import SyncStatusResponse
from src.core.config import settings
from src.core.observability import get_logger

log = get_logger(__name__)

_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days — enough for audit purposes
_KEY_PREFIX = "legal_ai:sync_run:"

_registry_singleton: Optional["_BaseRegistry"] = None


# ── Abstract protocol (not imported at runtime, for type-checking only) ───────

class _BaseRegistry:
    async def set(self, run_id: str, record: SyncStatusResponse) -> None:
        raise NotImplementedError

    async def get(self, run_id: str) -> Optional[SyncStatusResponse]:
        raise NotImplementedError

    async def close(self) -> None:
        pass


# ── In-memory fallback ────────────────────────────────────────────────────────

class InMemoryRegistry(_BaseRegistry):
    """
    Single-process implementation.  Loses state on restart.
    Suitable for local development and single-instance production deployments.
    """

    def __init__(self) -> None:
        self._store: dict[str, SyncStatusResponse] = {}

    async def set(self, run_id: str, record: SyncStatusResponse) -> None:
        self._store[run_id] = record

    async def get(self, run_id: str) -> Optional[SyncStatusResponse]:
        return self._store.get(run_id)


# ── Redis-backed registry ─────────────────────────────────────────────────────

class RedisRegistry(_BaseRegistry):
    """
    Multi-instance safe implementation using Redis as the shared store.

    Each record is stored as a JSON string with a TTL so stale runs are
    garbage-collected automatically.  No background cleanup job needed.
    """

    def __init__(self, redis_url: str) -> None:
        import redis.asyncio as aioredis
        self._client = aioredis.from_url(redis_url, decode_responses=True)

    async def set(self, run_id: str, record: SyncStatusResponse) -> None:
        key = f"{_KEY_PREFIX}{run_id}"
        await self._client.setex(key, _TTL_SECONDS, record.model_dump_json())

    async def get(self, run_id: str) -> Optional[SyncStatusResponse]:
        key = f"{_KEY_PREFIX}{run_id}"
        raw = await self._client.get(key)
        if raw is None:
            return None
        return SyncStatusResponse.model_validate_json(raw)

    async def close(self) -> None:
        await self._client.aclose()


# ── Factory ───────────────────────────────────────────────────────────────────

async def get_sync_registry() -> _BaseRegistry:
    """
    Return the process-level singleton registry.

    First call probes Redis if REDIS_URL is set; falls back to in-memory with
    a warning if Redis is unreachable or not configured.
    """
    global _registry_singleton

    if _registry_singleton is not None:
        return _registry_singleton

    if getattr(settings, "redis_url", None):
        try:
            import redis.asyncio as aioredis
            probe_client = aioredis.from_url(settings.redis_url)
            await probe_client.ping()
            await probe_client.aclose()

            _registry_singleton = RedisRegistry(settings.redis_url)
            log.info("sync_registry_backend", backend="redis", url=settings.redis_url)
            return _registry_singleton
        except Exception as exc:
            log.warning(
                "sync_registry_redis_unavailable",
                error=str(exc),
                fallback="in_memory",
                note="Run single-instance only until Redis is reachable",
            )

    _registry_singleton = InMemoryRegistry()
    log.info("sync_registry_backend", backend="in_memory")
    return _registry_singleton


async def reset_sync_registry() -> None:
    """Close and clear the singleton (useful in tests)."""
    global _registry_singleton
    if _registry_singleton is not None:
        await _registry_singleton.close()
        _registry_singleton = None
