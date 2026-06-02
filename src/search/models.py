"""
Domain models for the legal search/retrieval layer.

LegalCitation and RetrievedDocument are the canonical output types of the
hybrid search pipeline.  They live here (not in agents/) so any module can
import them without touching the agent orchestration layer.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class LegalCitation(BaseModel):
    law_name: str
    law_number: Optional[str] = None
    article_number: Optional[str] = None
    article_title: Optional[str] = None
    chapter: Optional[str] = None
    date_enacted: Optional[str] = None
    official_gazette_ref: Optional[str] = None
    amendment_status: str = "current"
    source_url: Optional[str] = None


class RetrievedDocument(BaseModel):
    chunk_id: str
    citation: LegalCitation
    text: str
    relevance_score: float
    legal_domain: str
