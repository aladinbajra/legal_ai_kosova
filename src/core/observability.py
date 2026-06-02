"""Structured logging + LangSmith + OpenTelemetry configuration."""
from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from src.core.config import settings


def configure_structlog() -> None:
    """Configure structlog for JSON-formatted structured logging."""
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if sys.stderr.isatty():
        # Human-readable output for local dev
        renderer = structlog.dev.ConsoleRenderer(colors=True)
    else:
        # JSON for production / log aggregators
        renderer = structlog.processors.JSONRenderer()

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # Silence noisy third-party loggers
    for noisy in ("httpx", "httpcore", "openai", "playwright"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def configure_opentelemetry() -> trace.Tracer:
    """Set up OTel tracing with console exporter (swap for OTLP in prod)."""
    resource = Resource.create({"service.name": "legal-ai-kosovo"})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    return trace.get_tracer("legal-ai-kosovo")


def configure_langsmith() -> None:
    """Configure LangSmith environment variables for automatic tracing."""
    import os
    if settings.langchain_tracing_v2 and settings.langchain_api_key:
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = settings.langchain_api_key
        os.environ["LANGCHAIN_PROJECT"] = settings.langchain_project
        os.environ["LANGCHAIN_ENDPOINT"] = settings.langchain_endpoint


def setup_observability() -> None:
    """Bootstrap all observability components. Call once at startup."""
    configure_structlog()
    configure_langsmith()
    # configure_opentelemetry()  # Uncomment when OTLP collector is available


# Application-level logger — use this everywhere
def get_logger(name: str) -> structlog.BoundLogger:
    return structlog.get_logger(name)
