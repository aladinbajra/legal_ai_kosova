"""Cross-encoder re-ranker: Cohere multilingual primary, TF-coverage fallback."""
from __future__ import annotations

import asyncio
import re
from functools import lru_cache
from typing import Optional

from src.core.config import settings
from src.core.observability import get_logger
from src.search.models import RetrievedDocument

log = get_logger(__name__)

_COHERE_MODEL = "rerank-multilingual-v3.0"   # Supports sq/sr/en
_MIN_DOCS_TO_RERANK = 2                        # Skip re-ranking for trivial result sets


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().strip())


# ── Fallback: term-frequency query coverage scorer ────────────────────────────

def _tf_coverage_score(query: str, text: str) -> float:
    """
    Lightweight local re-ranking signal.

    Computes what fraction of unique query terms appear in the document text.
    This is a zero-dependency, zero-latency fallback that keeps the ordering
    meaningful when Cohere is unavailable.

    Limitation: treats all terms equally (no IDF weighting).
    """
    query_terms = set(_normalise(query).split())
    doc_terms   = set(_normalise(text).split())
    if not query_terms:
        return 0.0
    overlap = len(query_terms & doc_terms) / len(query_terms)
    # Blend with the document's original RRF score (70/30) to preserve retrieval signal
    return overlap


# ── Cohere implementation ──────────────────────────────────────────────────────

async def _cohere_rerank(
    query: str,
    docs: list[RetrievedDocument],
    top_n: int,
    api_key: str,
) -> list[RetrievedDocument]:
    """Async Cohere rerank call. Returns re-ordered subset of docs."""
    import cohere

    co = cohere.AsyncClientV2(api_key=api_key)

    texts = [doc.text for doc in docs]

    try:
        response = await co.rerank(
            model=_COHERE_MODEL,
            query=query,
            documents=texts,
            top_n=top_n,
            return_documents=False,  # We already have the text; save tokens
        )
    finally:
        await co.close()

    # Build result in the order Cohere prefers
    reranked: list[RetrievedDocument] = []
    for result in response.results:
        doc = docs[result.index]
        # Inject Cohere score as relevance_score for downstream use
        reranked.append(
            RetrievedDocument(
                chunk_id=doc.chunk_id,
                citation=doc.citation,
                text=doc.text,
                relevance_score=round(result.relevance_score, 4),
                legal_domain=doc.legal_domain,
            )
        )

    return reranked


# ── Local fallback implementation ──────────────────────────────────────────────

def _local_rerank(
    query: str,
    docs: list[RetrievedDocument],
    top_n: int,
) -> list[RetrievedDocument]:
    """
    Local re-ranking using blended TF coverage + original RRF score.

    Score = 0.7 × tf_coverage + 0.3 × normalised_rrf_score

    No model downloads, no external calls, zero latency.
    Quality is noticeably lower than Cohere — this is a degraded fallback only.
    """
    if not docs:
        return docs

    # Normalise RRF scores to [0, 1] for blending
    max_score = max(d.relevance_score for d in docs) or 1.0
    min_score = min(d.relevance_score for d in docs)
    rng = max_score - min_score or 1.0

    scored: list[tuple[float, RetrievedDocument]] = []
    for doc in docs:
        tf  = _tf_coverage_score(query, doc.text)
        rrf = (doc.relevance_score - min_score) / rng
        combined = 0.7 * tf + 0.3 * rrf
        scored.append((combined, doc))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [doc for _, doc in scored[:top_n]]


# ── Public interface ──────────────────────────────────────────────────────────

class LegalReranker:
    """
    Orchestrates Cohere → local-fallback re-ranking.

    Thread-safe; can be used as a process-level singleton.
    """

    def __init__(self) -> None:
        self._cohere_key: Optional[str] = getattr(settings, "cohere_api_key", None) or None

    async def rerank(
        self,
        query: str,
        docs: list[RetrievedDocument],
        top_n: int,
    ) -> list[RetrievedDocument]:
        """
        Re-rank `docs` by relevance to `query`, returning at most `top_n` results.

        Always returns a non-empty list if `docs` is non-empty.
        Falls back gracefully if Cohere is unavailable.
        """
        if len(docs) <= _MIN_DOCS_TO_RERANK:
            return docs[:top_n]

        if self._cohere_key:
            try:
                reranked = await asyncio.wait_for(
                    _cohere_rerank(query, docs, top_n, self._cohere_key),
                    timeout=5.0,   # never block the pipeline for more than 5s
                )
                log.info("reranker_cohere_success", returned=len(reranked))
                return reranked
            except asyncio.TimeoutError:
                log.warning("reranker_cohere_timeout", fallback="local")
            except Exception as exc:
                log.warning("reranker_cohere_failed", error=str(exc)[:120], fallback="local")

        # Local fallback
        reranked = _local_rerank(query, docs, top_n)
        log.info("reranker_local_fallback", returned=len(reranked))
        return reranked


@lru_cache(maxsize=1)
def get_reranker() -> LegalReranker:
    """Process-level singleton reranker."""
    has_cohere = bool(getattr(settings, "cohere_api_key", None))
    log.info(
        "reranker_initialized",
        backend="cohere+local" if has_cohere else "local_only",
    )
    return LegalReranker()
