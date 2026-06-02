"""Async circuit breaker — CLOSED / OPEN / HALF_OPEN state machine."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Coroutine, Optional

from src.core.observability import get_logger

log = get_logger(__name__)


class CircuitBreakerOpenError(Exception):
    """Raised when a circuit breaker is OPEN and calls are rejected."""

    def __init__(self, name: str, retry_after: float) -> None:
        self.name = name
        self.retry_after = retry_after
        super().__init__(
            f"Circuit '{name}' is OPEN. Retry after {retry_after:.1f}s."
        )


class CircuitBreaker:
    """
    Thread-safe async circuit breaker.

    Parameters
    ──────────
    name              : str   — human-readable name (for logs/metrics)
    failure_threshold : int   — consecutive failures before opening
    reset_timeout     : float — seconds in OPEN before moving to HALF_OPEN
    half_open_max_calls: int  — concurrent probes allowed in HALF_OPEN (usually 1)
    """

    _CLOSED    = "closed"
    _OPEN      = "open"
    _HALF_OPEN = "half_open"

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        reset_timeout: float = 30.0,
        half_open_max_calls: int = 1,
    ) -> None:
        self.name               = name
        self.failure_threshold  = failure_threshold
        self.reset_timeout      = reset_timeout

        self._state             = self._CLOSED
        self._failures          = 0
        self._opened_at: float  = 0.0
        self._half_open_calls   = 0
        self._half_open_max     = half_open_max_calls
        self._lock              = asyncio.Lock()

    # ── State accessors ───────────────────────────────────────────────────────

    @property
    def state(self) -> str:
        return self._state

    @property
    def is_open(self) -> bool:
        return self._state == self._OPEN

    # ── Core logic ────────────────────────────────────────────────────────────

    async def call(
        self,
        func: Callable[..., Coroutine[Any, Any, Any]],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """
        Execute `func(*args, **kwargs)` through the circuit breaker.

        - CLOSED   → executes, tracks failures
        - HALF_OPEN → executes one probe call; other callers wait then re-check
        - OPEN     → raises CircuitBreakerOpenError immediately
        """
        await self._pre_call_check()

        try:
            result = await func(*args, **kwargs)
        except Exception as exc:
            await self._on_failure(exc)
            raise
        else:
            await self._on_success()
            return result

    async def _pre_call_check(self) -> None:
        async with self._lock:
            if self._state == self._CLOSED:
                return

            if self._state == self._OPEN:
                elapsed = time.monotonic() - self._opened_at
                if elapsed >= self.reset_timeout:
                    self._state = self._HALF_OPEN
                    self._half_open_calls = 0
                    log.info(
                        "circuit_breaker_half_open",
                        name=self.name,
                        elapsed_s=round(elapsed, 1),
                    )
                else:
                    retry_after = self.reset_timeout - elapsed
                    raise CircuitBreakerOpenError(self.name, retry_after)

            if self._state == self._HALF_OPEN:
                if self._half_open_calls >= self._half_open_max:
                    raise CircuitBreakerOpenError(self.name, retry_after=0.5)
                self._half_open_calls += 1

    async def _on_success(self) -> None:
        async with self._lock:
            if self._state == self._HALF_OPEN:
                self._state    = self._CLOSED
                self._failures = 0
                log.info("circuit_breaker_closed", name=self.name)
            elif self._state == self._CLOSED:
                self._failures = 0

    async def _on_failure(self, exc: Exception) -> None:
        async with self._lock:
            self._failures += 1
            log.warning(
                "circuit_breaker_failure",
                name=self.name,
                failures=self._failures,
                threshold=self.failure_threshold,
                error=str(exc)[:120],
            )

            should_open = (
                self._failures >= self.failure_threshold
                or self._state == self._HALF_OPEN  # any failure in probe → back to open
            )

            if should_open and self._state != self._OPEN:
                self._state     = self._OPEN
                self._opened_at = time.monotonic()
                log.error(
                    "circuit_breaker_opened",
                    name=self.name,
                    failures=self._failures,
                    reset_in_s=self.reset_timeout,
                )

    def reset(self) -> None:
        """Force-close the breaker (useful in tests or after a manual recovery)."""
        self._state    = self._CLOSED
        self._failures = 0
        self._opened_at = 0.0


# ── Pre-built breakers for the application's external dependencies ─────────────

qdrant_breaker = CircuitBreaker(
    name="qdrant",
    failure_threshold=5,
    reset_timeout=30.0,
)

openai_breaker = CircuitBreaker(
    name="openai",
    failure_threshold=3,   # OpenAI outages are less frequent but longer-lasting
    reset_timeout=60.0,
)

redis_breaker = CircuitBreaker(
    name="redis",
    failure_threshold=3,
    reset_timeout=15.0,
)
