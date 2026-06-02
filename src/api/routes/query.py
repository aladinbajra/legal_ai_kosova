"""
Query endpoints.
- POST /query          — full synchronous response
- POST /query/stream   — Server-Sent Events stream of agent progress + final result
"""
from __future__ import annotations

import json
import uuid
from typing import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sse_starlette.sse import EventSourceResponse

from src.middleware.auth import require_api_key
from src.middleware.rate_limiter import require_rate_limit

from src.agent.graph import run_query, stream_query_events
from src.api.models import (
    AgentEventSSE,
    CitationResponse,
    LegalAnalysisResponse,
    QueryRequest,
)
from src.core.exceptions import AgentError
from src.core.observability import get_logger

log = get_logger(__name__)

router = APIRouter(prefix="/query", tags=["Legal Query"])

_LOW_CONF_DISCLAIMER = (
    "Kjo analizë kaloi ciklin maksimal të rishikimit automatik. "
    "Ju lutemi verifikoni citatet me tekstin zyrtar të ligjit. | "
    "This analysis completed maximum automated review cycles. "
    "Please independently verify all citations against the official law text."
)

_STD_DISCLAIMER = (
    "Ky informacion ka qëllim informues dhe nuk përbën këshillim juridik. "
    "Konsultohuni me një avokat të licencuar në Kosovë për çështjet tuaja specifike. | "
    "This information is for informational purposes only and does not constitute legal advice. "
    "Consult a licensed attorney in Kosovo for your specific legal matters."
)


def _derive_confidence(state: dict) -> str:
    """Map graph state fields to a confidence level string for the API response."""
    if state.get("has_low_confidence_disclaimer"):
        return "low"
    retry_count = state.get("retry_count", 0)
    if retry_count >= 2:
        return "medium"
    chunks = state.get("retrieved_chunks", [])
    if len(chunks) < 3:
        return "medium"
    return "high"


def _build_analysis_response(
    session_id: str,
    query: str,
    state: dict,
) -> LegalAnalysisResponse:
    """
    Map the new AgentState (src/agent/graph.py) to the LegalAnalysisResponse
    contract expected by the API client.

    AgentState key differences from the old graph:
      - final_answer: str  (full prose answer with inline citations)
      - draft_citations: list[dict]  (structured citations from the drafter)
      - has_low_confidence_disclaimer: bool
      - retry_count: int

    The old graph had a separate LegalResponse object with applicable_laws,
    legal_analysis, practical_implications, important_caveats fields.
    We flatten the new state into the same API schema so callers are unaffected.
    """
    # Build CitationResponse list from the drafter's structured citations.
    # draft_citations dicts carry law_name, law_number, article_number, quote.
    # Fields not produced by the drafter (article_title, chapter, date_enacted, etc.)
    # are populated from the matching retrieved chunk when available.
    chunk_index: dict[str, dict] = {}
    for chunk in state.get("retrieved_chunks", []):
        art = str(chunk.get("article_number") or "").strip().lower()
        law = str(chunk.get("law_number") or chunk.get("law_name") or "").strip().lower()
        if art and law:
            chunk_index[f"{art}|{law}"] = chunk

    citations: list[CitationResponse] = []
    seen_cits: set[str] = set()
    for cit in state.get("draft_citations", []):
        law_name = cit.get("law_name") or ""
        law_number = cit.get("law_number") or None
        art_num = cit.get("article_number") or None

        dedup_key = f"{law_name}:{art_num}"
        if dedup_key in seen_cits:
            continue
        seen_cits.add(dedup_key)

        # Enrich citation with metadata from the retrieved chunk
        art_lower = str(art_num or "").lower()
        law_lower = str(law_number or law_name or "").lower()
        matching_chunk = chunk_index.get(f"{art_lower}|{law_lower}", {})

        citations.append(
            CitationResponse(
                law_name=law_name,
                law_number=law_number or matching_chunk.get("law_number") or None,
                article_number=art_num,
                article_title=matching_chunk.get("article_title") or None,
                chapter=matching_chunk.get("chapter") or None,
                date_enacted=matching_chunk.get("date_enacted") or None,
                official_gazette_ref=matching_chunk.get("official_gazette_ref") or None,
                amendment_status=matching_chunk.get("amendment_status") or "current",
                source_url=matching_chunk.get("source_url") or None,
            )
        )

    has_disclaimer = state.get("has_low_confidence_disclaimer", False)

    return LegalAnalysisResponse(
        session_id=session_id,
        query=query,
        applicable_laws=citations,
        # The new graph returns a single prose answer with inline citations.
        # We expose it as legal_analysis; the other two sections are derivable
        # from the text but are left empty to avoid fabricating structure.
        legal_analysis=state.get("final_answer") or "",
        practical_implications="",
        important_caveats="",
        confidence_level=_derive_confidence(state),
        disclaimer=_LOW_CONF_DISCLAIMER if has_disclaimer else _STD_DISCLAIMER,
        has_low_confidence_disclaimer=has_disclaimer,
        processing_metadata={
            "retry_count": state.get("retry_count", 0),
            "retrieved_chunks": len(state.get("retrieved_chunks", [])),
            "node_timings_ms": state.get("node_timings_ms", {}),
            "language": state.get("language", "sq"),
            "legal_domain": state.get("legal_domain", "general"),
        },
    )


@router.post(
    "",
    response_model=LegalAnalysisResponse,
    summary="Submit a legal research query",
    description=(
        "Processes the query through the full multi-agent pipeline "
        "(Analyzer → Retriever → Drafter → Critic) and returns a complete legal analysis."
    ),
)
async def query_legal(
    request: QueryRequest,
    _key: str = Depends(require_api_key),
    _rl:  None = Depends(require_rate_limit),
) -> LegalAnalysisResponse:
    session_id = request.session_id or str(uuid.uuid4())
    log.info("api_query_start", session_id=session_id, query=request.query[:80])

    try:
        final_state = await run_query(request.query, session_id=session_id)
    except AgentError as exc:
        log.error("api_query_agent_error", error=str(exc), session_id=session_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Agent pipeline error: {str(exc)}",
        )
    except Exception as exc:
        log.error("api_query_unexpected_error", error=str(exc), session_id=session_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unexpected error during query processing.",
        )

    if not final_state.get("final_answer"):
        error = final_state.get("error", "Unknown error — no response generated.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=error,
        )

    return _build_analysis_response(
        session_id=session_id,
        query=request.query,
        state=final_state,
    )


@router.post(
    "/stream",
    summary="Stream agent progress via Server-Sent Events",
    description=(
        "Opens an SSE stream. The client receives real-time events as each agent "
        "works: 'agent_start', 'retrieval_result', 'critique_result', 'final_response'. "
        "Use EventSource in the browser or httpx-sse in Python clients."
    ),
)
async def stream_query(
    request: QueryRequest,
    http_request: Request,
    _key: str = Depends(require_api_key),
    _rl:  None = Depends(require_rate_limit),
) -> EventSourceResponse:
    session_id = request.session_id or str(uuid.uuid4())
    log.info("api_stream_start", session_id=session_id, query=request.query[:80])

    async def event_generator() -> AsyncIterator[dict]:
        # Send initial handshake event
        yield {
            "event": "session",
            "data": json.dumps({"session_id": session_id}),
            "id": "0",
        }

        try:
            event_idx = 1
            async for evt in stream_query_events(request.query, session_id=session_id):
                if await http_request.is_disconnected():
                    log.info("api_stream_client_disconnected", session_id=session_id)
                    break

                # stream_query_events yields plain dicts — map to AgentEventSSE
                sse_payload = AgentEventSSE(
                    event_type=evt.get("event_type", "unknown"),
                    agent_name=evt.get("agent_name", "system"),
                    message=evt.get("message", ""),
                    data=evt.get("data"),
                    timestamp=evt.get("timestamp", ""),
                )

                yield {
                    "event": sse_payload.event_type,
                    "data": sse_payload.model_dump_json(),
                    "id": str(event_idx),
                }
                event_idx += 1

            # Send completion marker
            yield {
                "event": "done",
                "data": json.dumps({"session_id": session_id, "status": "complete"}),
                "id": str(event_idx),
            }

        except Exception as exc:
            log.error("api_stream_error", error=str(exc), session_id=session_id)
            yield {
                "event": "error",
                "data": json.dumps({"error": str(exc), "session_id": session_id}),
            }

    return EventSourceResponse(event_generator())
