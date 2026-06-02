"""Resilient LLM invocation: retry with exponential backoff + model fallback."""
from __future__ import annotations

import asyncio
import json
from functools import lru_cache
from typing import Optional

from langchain_core.messages import BaseMessage
from langchain_openai import ChatOpenAI

from src.core.config import settings
from src.core.observability import get_logger
from src.resilience.circuit_breaker import CircuitBreakerOpenError, openai_breaker

log = get_logger(__name__)

# ── Retry / fallback tuning ───────────────────────────────────────────────────

_MAX_PRIMARY_ATTEMPTS  = 2
_BASE_BACKOFF_S        = 1.0    # first retry waits 1s, second 2s
_OPENAI_TRANSIENT_CODES = {429, 500, 502, 503, 504}


# ── Cached LLM factories ──────────────────────────────────────────────────────

@lru_cache(maxsize=8)
def _build_llm(model: str, temperature: float) -> ChatOpenAI:
    """
    Build and cache a ChatOpenAI instance keyed by (model, temperature).

    lru_cache ensures we share connection pools across the process lifetime.
    Changing temperature creates a new instance but existing ones are kept warm.
    """
    return ChatOpenAI(
        model=model,
        temperature=temperature,
        api_key=settings.openai_api_key,
        response_format={"type": "json_object"},
        seed=42,
        max_retries=0,  # We handle retries ourselves for full control
    )


# ── Core resilient invocation ─────────────────────────────────────────────────

async def resilient_invoke(
    messages: list[BaseMessage],
    *,
    temperature: float = 0.0,
    primary_model: Optional[str] = None,
    fallback_model: Optional[str] = None,
) -> str:
    """
    Invoke the LLM with retry + fallback.  Returns the raw content string.

    Parameters
    ──────────
    messages       : LangChain message list (SystemMessage + HumanMessage)
    temperature    : Generation temperature (0.0 for deterministic, ≤0.1 for retries)
    primary_model  : Defaults to settings.openai_model (GPT-4o)
    fallback_model : Defaults to settings.openai_model_fast (GPT-4o-mini)

    Raises
    ──────
    CircuitBreakerOpenError  — OpenAI breaker is OPEN; fail fast
    Exception                — Both primary and fallback failed after all retries
    """
    primary_model  = primary_model  or settings.openai_model
    fallback_model = fallback_model or settings.openai_model_fast

    last_exc: Optional[Exception] = None

    for attempt_idx, model in enumerate([primary_model, fallback_model]):
        is_fallback = attempt_idx > 0
        label = "fallback" if is_fallback else "primary"

        for retry in range(_MAX_PRIMARY_ATTEMPTS):
            try:
                llm = _build_llm(model, temperature)
                response = await openai_breaker.call(llm.ainvoke, messages)

                if is_fallback:
                    log.warning(
                        "llm_fallback_used",
                        model=model,
                        fallback_attempt=attempt_idx,
                        retry=retry,
                    )

                return response.content

            except CircuitBreakerOpenError:
                # Breaker is open — no point retrying any model
                log.error("llm_circuit_breaker_open", name="openai")
                raise

            except Exception as exc:
                last_exc = exc
                is_transient = _is_transient_error(exc)
                log.warning(
                    "llm_invocation_failed",
                    model=model,
                    label=label,
                    retry=retry,
                    transient=is_transient,
                    error=str(exc)[:200],
                )

                if not is_transient:
                    break  # Non-transient (auth, invalid input) → skip remaining retries

                if retry < _MAX_PRIMARY_ATTEMPTS - 1:
                    backoff = _BASE_BACKOFF_S * (2 ** retry)
                    await asyncio.sleep(backoff)

    # All models exhausted
    log.error(
        "llm_all_fallbacks_exhausted",
        primary=primary_model,
        fallback=fallback_model,
        last_error=str(last_exc)[:200],
    )
    raise last_exc or RuntimeError("LLM invocation failed: all models exhausted")


def _is_transient_error(exc: Exception) -> bool:
    """True for errors that may resolve on retry (rate limits, 5xx, timeouts)."""
    from openai import APIStatusError, APITimeoutError, RateLimitError
    if isinstance(exc, (RateLimitError, APITimeoutError)):
        return True
    if isinstance(exc, APIStatusError) and exc.status_code in _OPENAI_TRANSIENT_CODES:
        return True
    return False
