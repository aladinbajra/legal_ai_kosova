"""Pydantic request/response models for the API layer."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=5, max_length=2000, description="Legal question in Albanian, Serbian, or English")
    session_id: Optional[str] = Field(None, description="Optional session ID for tracking/continuity")

    @field_validator("query")
    @classmethod
    def validate_query(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Query cannot be empty or whitespace only")
        return v


class CitationResponse(BaseModel):
    law_name: str
    law_number: Optional[str] = None
    article_number: Optional[str] = None
    article_title: Optional[str] = None
    chapter: Optional[str] = None
    date_enacted: Optional[str] = None
    official_gazette_ref: Optional[str] = None
    amendment_status: str = "current"
    source_url: Optional[str] = None


class LegalAnalysisResponse(BaseModel):
    session_id: str
    query: str
    applicable_laws: list[CitationResponse]
    legal_analysis: str
    practical_implications: str
    important_caveats: str
    confidence_level: str
    disclaimer: str
    has_low_confidence_disclaimer: bool
    processing_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class AgentEventSSE(BaseModel):
    """SSE event payload for frontend streaming."""
    event_type: str
    agent_name: str
    message: str
    data: Optional[dict[str, Any]] = None
    timestamp: str


class SyncRequest(BaseModel):
    since_date: Optional[str] = Field(
        None,
        description="ISO date string (YYYY-MM-DD). Only ingest documents published on/after this date.",
    )
    specific_url: Optional[str] = Field(
        None,
        description="If provided, ingest only this specific document URL.",
    )
    force_reprocess: bool = Field(
        False,
        description="If True, re-process documents already in the database.",
    )


class SyncStatusResponse(BaseModel):
    run_id: str
    status: str              # "started" | "completed" | "failed"
    total_discovered: int = 0
    already_processed: int = 0
    successfully_ingested: int = 0
    failed: int = 0
    errors: list[str] = Field(default_factory=list)
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at: Optional[str] = None


class HealthResponse(BaseModel):
    status: str
    version: str = "1.0.0"
    services: dict[str, str]
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class IngestionRecordResponse(BaseModel):
    id: int
    document_hash: str
    source_url: str
    law_name: Optional[str]
    status: str
    created_at: str
    updated_at: str
