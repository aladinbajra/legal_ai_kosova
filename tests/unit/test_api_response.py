"""
Unit tests for API response-building utilities in src/api/routes/query.py.

Covers:
  - _derive_confidence()       — maps graph state to confidence string
  - _build_analysis_response() — maps AgentState to LegalAnalysisResponse
"""
from __future__ import annotations

import pytest

from src.api.routes.query import _build_analysis_response, _derive_confidence


# ── Minimal AgentState stubs ───────────────────────────────────────────────────

def _state(**overrides) -> dict:
    base = {
        "has_low_confidence_disclaimer": False,
        "retry_count": 0,
        "retrieved_chunks": [],
        "draft_citations": [],
        "final_answer": "Sipas Nenit 72...",
        "language": "sq",
        "legal_domain": "labor",
        "node_timings_ms": {},
    }
    base.update(overrides)
    return base


# ═══════════════════════════════════════════════════════════════════════════════
# _derive_confidence()
# ═══════════════════════════════════════════════════════════════════════════════

class TestDeriveConfidence:

    def test_low_confidence_disclaimer_returns_low(self):
        state = _state(has_low_confidence_disclaimer=True, retry_count=0,
                       retrieved_chunks=[{}, {}, {}, {}])
        assert _derive_confidence(state) == "low"

    def test_two_retries_returns_medium(self):
        state = _state(retry_count=2, retrieved_chunks=[{}, {}, {}])
        assert _derive_confidence(state) == "medium"

    def test_fewer_than_3_chunks_returns_medium(self):
        state = _state(retry_count=0, retrieved_chunks=[{}, {}])
        assert _derive_confidence(state) == "medium"

    def test_zero_retries_and_3_plus_chunks_returns_high(self):
        state = _state(retry_count=0, retrieved_chunks=[{}, {}, {}])
        assert _derive_confidence(state) == "high"

    def test_zero_retries_and_many_chunks_returns_high(self):
        state = _state(retry_count=0, retrieved_chunks=[{}] * 10)
        assert _derive_confidence(state) == "high"

    def test_exactly_3_chunks_returns_high(self):
        state = _state(retry_count=0, retrieved_chunks=[{}, {}, {}])
        assert _derive_confidence(state) == "high"

    def test_one_retry_and_3_chunks_returns_high(self):
        state = _state(retry_count=1, retrieved_chunks=[{}, {}, {}])
        assert _derive_confidence(state) == "high"


# ═══════════════════════════════════════════════════════════════════════════════
# _build_analysis_response()
# ═══════════════════════════════════════════════════════════════════════════════

class TestBuildAnalysisResponse:

    def test_returns_correct_session_id_and_query(self):
        state = _state()
        resp = _build_analysis_response("sess-123", "Çfarë thotë neni 72?", state)
        assert resp.session_id == "sess-123"
        assert resp.query == "Çfarë thotë neni 72?"

    def test_final_answer_mapped_to_legal_analysis(self):
        state = _state(final_answer="Sipas Nenit 72, punëdhënësi mund...")
        resp = _build_analysis_response("s", "q", state)
        assert resp.legal_analysis == "Sipas Nenit 72, punëdhënësi mund..."

    def test_empty_final_answer_produces_empty_legal_analysis(self):
        state = _state(final_answer=None)
        resp = _build_analysis_response("s", "q", state)
        assert resp.legal_analysis == ""

    def test_disclaimer_set_for_low_confidence(self):
        state = _state(has_low_confidence_disclaimer=True)
        resp = _build_analysis_response("s", "q", state)
        assert resp.has_low_confidence_disclaimer is True
        assert "verify" in resp.disclaimer.lower() or "verifikoni" in resp.disclaimer.lower()

    def test_standard_disclaimer_when_no_low_confidence(self):
        state = _state(has_low_confidence_disclaimer=False)
        resp = _build_analysis_response("s", "q", state)
        assert resp.has_low_confidence_disclaimer is False
        assert "këshillim juridik" in resp.disclaimer or "legal advice" in resp.disclaimer

    def test_citations_deduplicated(self):
        citations = [
            {"law_name": "Ligji Punës", "law_number": "03/L-212", "article_number": "72"},
            {"law_name": "Ligji Punës", "law_number": "03/L-212", "article_number": "72"},  # dup
            {"law_name": "Ligji Punës", "law_number": "03/L-212", "article_number": "73"},
        ]
        state = _state(draft_citations=citations)
        resp = _build_analysis_response("s", "q", state)
        assert len(resp.applicable_laws) == 2

    def test_citation_enriched_from_matching_chunk(self):
        citations = [
            {"law_name": "Ligji Punës", "law_number": "03/L-212", "article_number": "72"},
        ]
        chunks = [{
            "article_number": "72",
            "law_name": "Ligji Punës",
            "law_number": "03/L-212",
            "article_title": "Ndërprerja e kontratës",
            "chapter": "Kreu VII",
            "date_enacted": "2010-10-28",
            "official_gazette_ref": "GZK Nr. 77",
            "amendment_status": "current",
            "source_url": "https://gzk.rks-gov.net/test",
        }]
        state = _state(draft_citations=citations, retrieved_chunks=chunks)
        resp = _build_analysis_response("s", "q", state)
        assert len(resp.applicable_laws) == 1
        cit = resp.applicable_laws[0]
        assert cit.article_title == "Ndërprerja e kontratës"
        assert cit.chapter == "Kreu VII"
        assert cit.date_enacted == "2010-10-28"
        assert cit.official_gazette_ref == "GZK Nr. 77"

    def test_processing_metadata_included(self):
        state = _state(retry_count=1, retrieved_chunks=[{}, {}],
                       node_timings_ms={"analyze_query": 120.5})
        resp = _build_analysis_response("s", "q", state)
        assert resp.processing_metadata["retry_count"] == 1
        assert resp.processing_metadata["retrieved_chunks"] == 2
        assert resp.processing_metadata["node_timings_ms"]["analyze_query"] == 120.5

    def test_confidence_high_for_clean_state(self):
        state = _state(retry_count=0, retrieved_chunks=[{}, {}, {}])
        resp = _build_analysis_response("s", "q", state)
        assert resp.confidence_level == "high"

    def test_no_citations_in_state_produces_empty_list(self):
        state = _state(draft_citations=[])
        resp = _build_analysis_response("s", "q", state)
        assert resp.applicable_laws == []
