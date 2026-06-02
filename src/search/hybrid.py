"""
Hybrid search (dense + sparse RRF) against the Qdrant legal corpus.

This module is the single retrieval interface for the agent pipeline.
It replaces src/agents/tools.py, which was incorrectly placed in the
agent orchestration package.

Public API:
    HybridSearchInput   — search parameters
    hybrid_search       — async function returning list[RetrievedDocument]
"""
from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any, Optional

from openai import AsyncOpenAI
from pydantic import BaseModel, Field
from qdrant_client.http import models as qmodels

from src.core.config import settings
from src.core.observability import get_logger
from src.db.qdrant import (
    DENSE_VECTOR,
    FIELD_AMENDMENT_STATUS,
    FIELD_ARTICLE_NUMBER,
    FIELD_ARTICLE_TITLE,
    FIELD_CHAPTER,
    FIELD_DATE_ENACTED,
    FIELD_LANGUAGE,
    FIELD_LAW_NAME,
    FIELD_LAW_NUMBER,
    FIELD_LEGAL_DOMAIN,
    FIELD_OG_REFERENCE,
    FIELD_SOURCE_URL,
    FIELD_TEXT,
    SPARSE_VECTOR,
    get_qdrant_client,
)
from src.search.models import LegalCitation, RetrievedDocument

log = get_logger(__name__)



class HybridSearchInput(BaseModel):
    semantic_query: str = Field(description="Natural-language query for semantic similarity search")
    keyword_terms: list[str] = Field(default_factory=list, description="BM25 keyword terms")
    top_k: int = Field(default=8, ge=3, le=20)
    legal_domain_filter: Optional[list[str]] = Field(None)
    date_start: Optional[str] = Field(None, description="ISO date e.g. '2020-01-01'")
    date_end: Optional[str] = Field(None, description="ISO date")
    amendment_status: Optional[str] = Field(None, description="'current' to exclude repealed laws")
    language: Optional[str] = Field(None, description="'sq' | 'sr' | 'en'")
    law_name_hint: Optional[str] = Field(None)


# ── Embedding helpers ─────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _get_openai_client() -> AsyncOpenAI:
    """
    Singleton AsyncOpenAI client — created once, reused across all embedding calls.

    Creating a new client per call instantiates a new httpx connection pool,
    wasting resources and adding latency.  The singleton shares one pool for
    the process lifetime, which is correct and thread/task-safe.
    """
    return AsyncOpenAI(api_key=settings.openai_api_key)


async def _embed_dense(query: str) -> list[float]:
    client = _get_openai_client()
    response = await client.embeddings.create(
        model=settings.openai_embedding_model,
        input=query,
        dimensions=settings.openai_embedding_dimensions,
        encoding_format="float",
    )
    return response.data[0].embedding


def _embed_sparse(text: str) -> qmodels.SparseVector:
    try:
        from fastembed import SparseTextEmbedding
        model = SparseTextEmbedding(model_name=settings.qdrant_sparse_model)
        emb = next(iter(model.embed([text])))
        indices = emb.indices.tolist() if hasattr(emb.indices, "tolist") else list(emb.indices)
        values = emb.values.tolist() if hasattr(emb.values, "tolist") else list(emb.values)
        return qmodels.SparseVector(indices=indices, values=values)
    except Exception as exc:
        log.warning("sparse_embedding_failed", error=str(exc))
        return qmodels.SparseVector(indices=[], values=[])


# ── Filter builder ────────────────────────────────────────────────────────────

def _build_filter(inp: HybridSearchInput) -> Optional[qmodels.Filter]:
    must: list[qmodels.Condition] = []

    if inp.legal_domain_filter:
        must.append(qmodels.FieldCondition(
            key=FIELD_LEGAL_DOMAIN,
            match=qmodels.MatchAny(any=inp.legal_domain_filter),
        ))

    if inp.amendment_status:
        must.append(qmodels.FieldCondition(
            key=FIELD_AMENDMENT_STATUS,
            match=qmodels.MatchValue(value=inp.amendment_status),
        ))

    if inp.language:
        must.append(qmodels.FieldCondition(
            key=FIELD_LANGUAGE,
            match=qmodels.MatchValue(value=inp.language),
        ))

    if inp.law_name_hint:
        must.append(qmodels.FieldCondition(
            key=FIELD_LAW_NAME,
            match=qmodels.MatchText(text=inp.law_name_hint),
        ))

    if inp.date_start or inp.date_end:
        date_range: dict[str, Any] = {}
        if inp.date_start:
            date_range["gte"] = inp.date_start
        if inp.date_end:
            date_range["lte"] = inp.date_end
        must.append(qmodels.FieldCondition(
            key=FIELD_DATE_ENACTED,
            range=qmodels.Range(**date_range),
        ))

    return qmodels.Filter(must=must) if must else None


# ── Result mapper ─────────────────────────────────────────────────────────────

def _hit_to_document(hit: qmodels.ScoredPoint) -> RetrievedDocument:
    p = hit.payload or {}
    return RetrievedDocument(
        chunk_id=str(hit.id),
        citation=LegalCitation(
            law_name=p.get(FIELD_LAW_NAME, "Unknown Law"),
            law_number=p.get(FIELD_LAW_NUMBER) or None,
            article_number=p.get(FIELD_ARTICLE_NUMBER) or None,
            article_title=p.get(FIELD_ARTICLE_TITLE) or None,
            chapter=p.get(FIELD_CHAPTER) or None,
            date_enacted=p.get(FIELD_DATE_ENACTED) or None,
            official_gazette_ref=p.get(FIELD_OG_REFERENCE) or None,
            amendment_status=p.get(FIELD_AMENDMENT_STATUS, "current"),
            source_url=p.get(FIELD_SOURCE_URL) or None,
        ),
        text=p.get(FIELD_TEXT, ""),
        relevance_score=hit.score or 0.0,
        legal_domain=p.get(FIELD_LEGAL_DOMAIN, "general"),
    )


# ── Public search function ────────────────────────────────────────────────────

async def hybrid_search(inp: HybridSearchInput) -> list[RetrievedDocument]:
    """
    Hybrid vector search combining dense (OpenAI) + sparse (SPLADE) vectors
    via Reciprocal Rank Fusion.  Falls back to dense-only if fastembed is
    unavailable or the sparse vector is empty.

    RRF is used instead of weighted (α·dense + β·sparse) sums because it is
    parameter-free and consistently outperforms hand-tuned weights on legal
    corpora where exact terminology (sparse) and contextual meaning (dense)
    both matter.
    """
    client = get_qdrant_client()
    metadata_filter = _build_filter(inp)
    keyword_text = " ".join(inp.keyword_terms) if inp.keyword_terms else inp.semantic_query

    log.info(
        "hybrid_search_start",
        query=inp.semantic_query[:80],
        top_k=inp.top_k,
        domains=inp.legal_domain_filter,
    )

    dense_vector, sparse_vector = await asyncio.gather(
        _embed_dense(inp.semantic_query),
        asyncio.get_event_loop().run_in_executor(None, _embed_sparse, keyword_text),
    )

    if sparse_vector.indices:
        results = await client.query_points(
            collection_name=settings.qdrant_collection,
            prefetch=[
                qmodels.Prefetch(
                    query=dense_vector,
                    using=DENSE_VECTOR,
                    limit=inp.top_k * 2,
                    filter=metadata_filter,
                ),
                qmodels.Prefetch(
                    query=sparse_vector.model_dump(),
                    using=SPARSE_VECTOR,
                    limit=inp.top_k * 2,
                    filter=metadata_filter,
                ),
            ],
            query=qmodels.FusionQuery(fusion=qmodels.Fusion.RRF),
            limit=inp.top_k,
            with_payload=True,
        )
    else:
        results = await client.query_points(
            collection_name=settings.qdrant_collection,
            query=dense_vector,
            using=DENSE_VECTOR,
            limit=inp.top_k,
            query_filter=metadata_filter,
            with_payload=True,
        )

    docs = [_hit_to_document(hit) for hit in results.points]
    docs = [d for d in docs if d.relevance_score >= settings.min_relevance_score]

    log.info("hybrid_search_complete", returned=len(docs))
    return docs


# Backwards-compat alias so any code still referencing the old name works.
hybrid_search_legal_db = hybrid_search
