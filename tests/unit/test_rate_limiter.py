"""
Unit tests for the in-memory token-bucket rate limiter
(src/middleware/rate_limiter.py — InMemoryRateLimiter / _InMemoryBucket).

Tests cover:
  - _InMemoryBucket.consume(): allow, deny, token refill
  - InMemoryRateLimiter: per-client isolation
  - _extract_client_id(): header priority order

Redis backend is NOT tested here — it requires a live Redis instance.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from src.middleware.rate_limiter import (
    BUCKET_CAPACITY,
    InMemoryRateLimiter,
    REFILL_RATE_PER_S,
    _InMemoryBucket,
    _extract_client_id,
)


# ═══════════════════════════════════════════════════════════════════════════════
# _InMemoryBucket
# ═══════════════════════════════════════════════════════════════════════════════

class TestInMemoryBucket:

    async def test_first_request_is_allowed(self):
        bucket = _InMemoryBucket()
        allowed, remaining, retry_after = await bucket.consume()
        assert allowed is True
        assert remaining == BUCKET_CAPACITY - 1
        assert retry_after == 0

    async def test_drains_to_zero_and_denies(self):
        bucket = _InMemoryBucket()
        for _ in range(BUCKET_CAPACITY):
            allowed, _, _ = await bucket.consume()
            assert allowed is True
        # Bucket is now empty
        allowed, remaining, retry_after = await bucket.consume()
        assert allowed is False
        assert remaining == 0
        assert retry_after > 0

    async def test_denied_request_has_positive_retry_after(self):
        bucket = _InMemoryBucket()
        for _ in range(BUCKET_CAPACITY):
            await bucket.consume()
        _, _, retry_after = await bucket.consume()
        assert retry_after >= 1

    async def test_tokens_refill_over_time(self):
        bucket = _InMemoryBucket()
        # Drain completely
        for _ in range(BUCKET_CAPACITY):
            await bucket.consume()
        allowed, _, _ = await bucket.consume()
        assert allowed is False

        # Wait for at least one token to refill
        wait_s = 1.0 / REFILL_RATE_PER_S + 0.1
        await asyncio.sleep(wait_s)

        allowed, remaining, _ = await bucket.consume()
        assert allowed is True

    async def test_concurrent_requests_are_serialized(self):
        """Lock prevents race conditions — total allowed ≤ BUCKET_CAPACITY."""
        bucket = _InMemoryBucket()
        results = await asyncio.gather(*[bucket.consume() for _ in range(BUCKET_CAPACITY + 5)])
        allowed_count = sum(1 for allowed, _, _ in results if allowed)
        assert allowed_count == BUCKET_CAPACITY


# ═══════════════════════════════════════════════════════════════════════════════
# InMemoryRateLimiter — per-client isolation
# ═══════════════════════════════════════════════════════════════════════════════

class TestInMemoryRateLimiter:

    async def test_different_clients_have_independent_buckets(self):
        limiter = InMemoryRateLimiter()
        # Drain client A
        for _ in range(BUCKET_CAPACITY):
            await limiter.check("client-A")
        allowed_a, _, _ = await limiter.check("client-A")
        # Client B should still be allowed
        allowed_b, _, _ = await limiter.check("client-B")
        assert allowed_a is False
        assert allowed_b is True

    async def test_same_client_shares_bucket(self):
        limiter = InMemoryRateLimiter()
        for _ in range(BUCKET_CAPACITY):
            await limiter.check("shared-client")
        allowed, _, _ = await limiter.check("shared-client")
        assert allowed is False

    async def test_new_client_starts_with_full_bucket(self):
        limiter = InMemoryRateLimiter()
        allowed, remaining, _ = await limiter.check("brand-new-client-xyz")
        assert allowed is True
        assert remaining == BUCKET_CAPACITY - 1


# ═══════════════════════════════════════════════════════════════════════════════
# _extract_client_id — header priority
# ═══════════════════════════════════════════════════════════════════════════════

class TestExtractClientId:
    """Uses mock Request objects to test header priority."""

    class _MockRequest:
        def __init__(self, headers: dict, client_host: str = "127.0.0.1"):
            self.headers = headers
            self.client = type("Client", (), {"host": client_host})()

    def test_api_key_takes_priority(self):
        req = self._MockRequest({
            "x-api-key": "my-secret-key-12345",
            "x-forwarded-for": "10.0.0.1",
        })
        client_id = _extract_client_id(req)
        assert client_id.startswith("key:")
        assert "my-secret-key" in client_id

    def test_forwarded_for_used_when_no_api_key(self):
        req = self._MockRequest({
            "x-forwarded-for": "203.0.113.5, 10.0.0.1",
        })
        client_id = _extract_client_id(req)
        assert client_id == "ip:203.0.113.5"

    def test_direct_ip_used_as_fallback(self):
        req = self._MockRequest({})
        client_id = _extract_client_id(req)
        assert client_id == "ip:127.0.0.1"

    def test_api_key_truncated_to_16_chars(self):
        long_key = "a" * 64
        req = self._MockRequest({"x-api-key": long_key})
        client_id = _extract_client_id(req)
        # "key:" prefix + 16 chars of key
        assert len(client_id) == len("key:") + 16
