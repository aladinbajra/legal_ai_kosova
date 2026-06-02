"""
Unit tests for the async CircuitBreaker state machine (src/resilience/circuit_breaker.py).

Covers:
  - CLOSED → OPEN transition on consecutive failures
  - OPEN → raises CircuitBreakerOpenError immediately
  - OPEN → HALF_OPEN after reset_timeout
  - HALF_OPEN → CLOSED on success
  - HALF_OPEN → OPEN on failure (probe fails)
  - reset() force-closes the breaker
  - Successful calls reset the failure counter
"""
from __future__ import annotations

import asyncio

import pytest

from src.resilience.circuit_breaker import CircuitBreaker, CircuitBreakerOpenError


# ── helpers ──────────────────────────────────────────────────────────────────

async def _succeed() -> str:
    return "ok"

async def _fail() -> None:
    raise ValueError("simulated failure")


# ═══════════════════════════════════════════════════════════════════════════════
# CLOSED state
# ═══════════════════════════════════════════════════════════════════════════════

class TestClosedState:

    async def test_successful_call_passes_through(self):
        cb = CircuitBreaker("test", failure_threshold=3, reset_timeout=1.0)
        result = await cb.call(_succeed)
        assert result == "ok"
        assert cb.state == "closed"

    async def test_failure_below_threshold_stays_closed(self):
        cb = CircuitBreaker("test", failure_threshold=3, reset_timeout=1.0)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "closed"

    async def test_success_resets_failure_counter(self):
        cb = CircuitBreaker("test", failure_threshold=3, reset_timeout=1.0)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        # Two failures but then a success — counter resets
        await cb.call(_succeed)
        # One more failure should not open (counter was reset)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "closed"


# ═══════════════════════════════════════════════════════════════════════════════
# CLOSED → OPEN transition
# ═══════════════════════════════════════════════════════════════════════════════

class TestOpenTransition:

    async def test_opens_after_threshold_failures(self):
        cb = CircuitBreaker("test", failure_threshold=3, reset_timeout=30.0)
        for _ in range(3):
            with pytest.raises(ValueError):
                await cb.call(_fail)
        assert cb.state == "open"

    async def test_open_rejects_calls_immediately(self):
        cb = CircuitBreaker("test", failure_threshold=2, reset_timeout=30.0)
        for _ in range(2):
            with pytest.raises(ValueError):
                await cb.call(_fail)
        assert cb.state == "open"

        with pytest.raises(CircuitBreakerOpenError) as exc_info:
            await cb.call(_succeed)
        assert "open" in str(exc_info.value).lower()

    async def test_open_error_contains_retry_after(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout=10.0)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        with pytest.raises(CircuitBreakerOpenError) as exc_info:
            await cb.call(_succeed)
        assert exc_info.value.retry_after > 0


# ═══════════════════════════════════════════════════════════════════════════════
# OPEN → HALF_OPEN → CLOSED
# ═══════════════════════════════════════════════════════════════════════════════

class TestHalfOpenRecovery:

    async def test_transitions_to_half_open_after_timeout(self, monkeypatch):
        import time
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout=0.01)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "open"

        await asyncio.sleep(0.05)  # wait past reset_timeout

        # Next call enters HALF_OPEN and succeeds → CLOSED
        result = await cb.call(_succeed)
        assert result == "ok"
        assert cb.state == "closed"

    async def test_half_open_failure_returns_to_open(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout=0.01)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "open"

        await asyncio.sleep(0.05)

        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "open"

    async def test_half_open_blocks_concurrent_probes(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout=0.01,
                            half_open_max_calls=1)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        await asyncio.sleep(0.05)

        # First concurrent probe should be allowed (transitions to HALF_OPEN)
        # Second should be rejected immediately
        async def slow_succeed():
            await asyncio.sleep(0.1)
            return "ok"

        task1 = asyncio.create_task(cb.call(slow_succeed))
        await asyncio.sleep(0.01)  # let task1 start and enter HALF_OPEN

        with pytest.raises(CircuitBreakerOpenError):
            await cb.call(_succeed)

        await task1


# ═══════════════════════════════════════════════════════════════════════════════
# reset()
# ═══════════════════════════════════════════════════════════════════════════════

class TestReset:

    async def test_reset_force_closes_open_breaker(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout=999.0)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "open"

        cb.reset()
        assert cb.state == "closed"

        result = await cb.call(_succeed)
        assert result == "ok"

    async def test_reset_clears_failure_count(self):
        cb = CircuitBreaker("test", failure_threshold=3, reset_timeout=999.0)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        # 2 failures accumulated — reset before threshold
        cb.reset()
        # After reset, need threshold failures again to open
        with pytest.raises(ValueError):
            await cb.call(_fail)
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "closed"  # not yet at threshold=3
        with pytest.raises(ValueError):
            await cb.call(_fail)
        assert cb.state == "open"


# ═══════════════════════════════════════════════════════════════════════════════
# Pre-built singletons
# ═══════════════════════════════════════════════════════════════════════════════

class TestPrebuiltBreakers:

    def test_openai_breaker_exists_and_is_closed(self):
        from src.resilience.circuit_breaker import openai_breaker
        assert openai_breaker.state == "closed"
        assert openai_breaker.name == "openai"

    def test_qdrant_breaker_exists_and_is_closed(self):
        from src.resilience.circuit_breaker import qdrant_breaker
        assert qdrant_breaker.state == "closed"
        assert qdrant_breaker.name == "qdrant"
