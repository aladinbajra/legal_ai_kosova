"""Token-bucket rate limiter: Redis (atomic Lua) or in-memory fallback."""
from __future__ import annotations

import asyncio
import time
from collections import deque
from functools import lru_cache
from typing import Optional

from fastapi import HTTPException, Request, status

from src.core.config import settings
from src.core.observability import get_logger

log = get_logger(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────

BUCKET_CAPACITY   = 10        # max burst — tokens per bucket
REFILL_RATE_PER_S = 10 / 60  # 10 requests per minute → 0.1667 tokens/second
BUCKET_TTL_S      = 300       # Redis key expiry (seconds) — 5-minute inactivity window

# Lua script: atomic token-bucket check + decrement
# Returns: [allowed (0|1), remaining_tokens (int), retry_after_seconds (int)]
_BUCKET_LUA = """
local tokens_key  = KEYS[1]
local ts_key      = KEYS[2]
local capacity    = tonumber(ARGV[1])
local rate        = tonumber(ARGV[2])
local now         = tonumber(ARGV[3])
local cost        = tonumber(ARGV[4])
local ttl         = tonumber(ARGV[5])

local tokens  = tonumber(redis.call('GET', tokens_key))
local last_ts = tonumber(redis.call('GET', ts_key))

if tokens  == nil then tokens  = capacity end
if last_ts == nil then last_ts = now      end

local elapsed   = math.max(0, now - last_ts)
local refilled  = math.min(capacity, tokens + elapsed * rate)

if refilled >= cost then
    local remaining = refilled - cost
    redis.call('SETEX', tokens_key, ttl, tostring(remaining))
    redis.call('SETEX', ts_key,     ttl, tostring(now))
    return {1, math.floor(remaining), 0}
else
    redis.call('SETEX', tokens_key, ttl, tostring(refilled))
    redis.call('SETEX', ts_key,     ttl, tostring(now))
    local retry_after = math.ceil((cost - refilled) / rate)
    return {0, math.floor(refilled), retry_after}
end
"""


# ── Backend implementations ────────────────────────────────────────────────────

class _InMemoryBucket:
    """Per-client in-memory token bucket for single-instance fallback."""

    def __init__(self) -> None:
        self.tokens = float(BUCKET_CAPACITY)
        self.last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def consume(self) -> tuple[bool, int, int]:
        """Returns (allowed, remaining, retry_after_seconds)."""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(BUCKET_CAPACITY, self.tokens + elapsed * REFILL_RATE_PER_S)
            self.last_refill = now

            if self.tokens >= 1:
                self.tokens -= 1
                return True, int(self.tokens), 0
            else:
                retry_after = int((1 - self.tokens) / REFILL_RATE_PER_S) + 1
                return False, 0, retry_after


class InMemoryRateLimiter:
    """
    Process-local rate limiter.  Works for single-instance deployments.
    Not shared across multiple uvicorn workers or Kubernetes pods.
    """

    def __init__(self) -> None:
        self._buckets: dict[str, _InMemoryBucket] = {}
        self._cleanup_lock = asyncio.Lock()
        self._request_count = 0

    def _get_bucket(self, client_id: str) -> _InMemoryBucket:
        if client_id not in self._buckets:
            self._buckets[client_id] = _InMemoryBucket()
        return self._buckets[client_id]

    async def check(self, client_id: str) -> tuple[bool, int, int]:
        self._request_count += 1
        # Periodic cleanup of stale buckets (every 1000 requests)
        if self._request_count % 1000 == 0:
            async with self._cleanup_lock:
                cutoff = time.monotonic() - BUCKET_TTL_S
                self._buckets = {
                    k: v for k, v in self._buckets.items()
                    if v.last_refill > cutoff
                }
        bucket = self._get_bucket(client_id)
        return await bucket.consume()


class RedisRateLimiter:
    """
    Redis-backed token bucket limiter.  Correct across any number of instances.
    Uses a Lua script evaluated atomically — zero TOCTOU race conditions.
    """

    def __init__(self, redis_url: str) -> None:
        import redis.asyncio as aioredis
        self._client = aioredis.from_url(redis_url, decode_responses=True)
        self._script: Optional[object] = None

    async def _get_script(self):
        if self._script is None:
            self._script = self._client.register_script(_BUCKET_LUA)
        return self._script

    async def check(self, client_id: str) -> tuple[bool, int, int]:
        tokens_key = f"rl:tok:{client_id}"
        ts_key     = f"rl:ts:{client_id}"
        now_ms     = time.time()

        script = await self._get_script()
        result = await script(
            keys=[tokens_key, ts_key],
            args=[
                BUCKET_CAPACITY,
                REFILL_RATE_PER_S,
                now_ms,
                1,               # cost per request
                BUCKET_TTL_S,
            ],
        )
        allowed      = bool(result[0])
        remaining    = int(result[1])
        retry_after  = int(result[2])
        return allowed, remaining, retry_after


# ── Factory singleton ─────────────────────────────────────────────────────────

_limiter_instance: Optional[InMemoryRateLimiter | RedisRateLimiter] = None
_limiter_init_lock = asyncio.Lock()


async def _get_limiter() -> InMemoryRateLimiter | RedisRateLimiter:
    global _limiter_instance

    if _limiter_instance is not None:
        return _limiter_instance

    async with _limiter_init_lock:
        if _limiter_instance is not None:  # re-check after acquiring lock
            return _limiter_instance

        if getattr(settings, "redis_url", None):
            try:
                import redis.asyncio as aioredis
                probe = aioredis.from_url(settings.redis_url)
                await probe.ping()
                await probe.aclose()
                _limiter_instance = RedisRateLimiter(settings.redis_url)
                log.info("rate_limiter_backend", backend="redis")
                return _limiter_instance
            except Exception as exc:
                log.warning(
                    "rate_limiter_redis_unavailable",
                    error=str(exc),
                    fallback="in_memory",
                    note="Rate limits are NOT shared across instances",
                )

        _limiter_instance = InMemoryRateLimiter()
        log.info("rate_limiter_backend", backend="in_memory")
        return _limiter_instance


# ── Client ID extraction ──────────────────────────────────────────────────────

def _extract_client_id(request: Request) -> str:
    """
    Identify the client for rate-limiting purposes.

    Priority:
    1. X-API-Key header (authenticated clients get a named bucket — fair per-user)
    2. X-Forwarded-For header (behind a load balancer / proxy)
    3. Direct client IP (direct connection)

    Prefer key-based identification so legitimate power users aren't throttled
    by a noisy neighbour sharing the same NAT IP.
    """
    api_key = request.headers.get("x-api-key", "").strip()
    if api_key:
        # Truncate key for the bucket identifier (don't log the full key)
        return f"key:{api_key[:16]}"

    forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded_for:
        return f"ip:{forwarded_for}"

    return f"ip:{request.client.host if request.client else 'unknown'}"


# ── FastAPI dependency ────────────────────────────────────────────────────────

async def require_rate_limit(request: Request) -> None:
    """
    FastAPI dependency — enforces the token bucket limit.

    On denial: raises HTTP 429 with Retry-After + X-RateLimit-* headers.
    On success: injects X-RateLimit-Remaining and X-RateLimit-Limit headers
    into the response via request.state (picked up by the timing middleware).

    Wire up:
        @router.post("/query")
        async def query(..., _: None = Depends(require_rate_limit)):
    """
    client_id = _extract_client_id(request)
    limiter = await _get_limiter()
    allowed, remaining, retry_after = await limiter.check(client_id)

    # Attach rate-limit headers to the response regardless of outcome
    request.state.rate_limit_remaining = remaining
    request.state.rate_limit_limit     = BUCKET_CAPACITY

    if not allowed:
        log.warning(
            "rate_limit_exceeded",
            client_id=client_id,
            retry_after=retry_after,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded. You may send up to {BUCKET_CAPACITY} requests "
                f"per minute. Retry after {retry_after} seconds."
            ),
            headers={
                "Retry-After":             str(retry_after),
                "X-RateLimit-Limit":       str(BUCKET_CAPACITY),
                "X-RateLimit-Remaining":   "0",
                "X-RateLimit-Reset":       str(int(time.time()) + retry_after),
            },
        )
