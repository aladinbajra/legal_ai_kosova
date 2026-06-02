"""
Embeds LegalChunk objects and upserts them into Qdrant using hybrid
(dense + sparse) vector representations for precise legal retrieval.
"""
from __future__ import annotations

import asyncio
from typing import Sequence

from openai import AsyncOpenAI
from qdrant_client.http import models as qmodels
from tenacity import retry, stop_after_attempt, wait_exponential

from src.core.config import settings
from src.core.exceptions import EmbeddingError, VectorStoreError
from src.core.observability import get_logger
from src.db.qdrant import (
    DENSE_VECTOR,
    FIELD_AMENDMENT_STATUS,
    FIELD_ARTICLE_NUMBER,
    FIELD_CHAPTER,
    FIELD_CHUNK_INDEX,
    FIELD_DATE_ENACTED,
    FIELD_DOCUMENT_HASH,
    FIELD_LANGUAGE,
    FIELD_LAW_NAME,
    FIELD_LAW_NUMBER,
    FIELD_LEGAL_DOMAIN,
    FIELD_OG_REFERENCE,
    FIELD_SOURCE_URL,
    FIELD_TEXT,
    FIELD_TOTAL_CHUNKS,
    SPARSE_VECTOR,
    get_qdrant_client,
)
from src.ingestion.chunker import LegalChunk

log = get_logger(__name__)

_EMBED_BATCH_SIZE = 32


class LegalEmbedder:
    """
    Handles dense embedding via OpenAI and sparse embedding via FastEmbed (SPLADE),
    then upserts to Qdrant in batches.
    """

    def __init__(self) -> None:
        self._openai = AsyncOpenAI(api_key=settings.openai_api_key)
        self._sparse_model = self._init_sparse_model()

    def _init_sparse_model(self):
        """Initialize FastEmbed sparse model (SPLADE) for BM25-style keyword matching."""
        try:
            from fastembed import SparseTextEmbedding
            return SparseTextEmbedding(model_name=settings.qdrant_sparse_model)
        except Exception as exc:
            log.warning(
                "sparse_model_init_failed",
                error=str(exc),
                fallback="BM25 sparse encoding disabled — using dense only",
            )
            return None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    async def _embed_dense_batch(self, texts: list[str]) -> list[list[float]]:
        """Call OpenAI embeddings API for a batch of texts."""
        try:
            response = await self._openai.embeddings.create(
                model=settings.openai_embedding_model,
                input=texts,
                dimensions=settings.openai_embedding_dimensions,
                encoding_format="float",
            )
            return [item.embedding for item in sorted(response.data, key=lambda x: x.index)]
        except Exception as exc:
            raise EmbeddingError(f"OpenAI embedding failed: {exc}") from exc

    def _embed_sparse_batch(
        self, texts: list[str]
    ) -> list[qmodels.SparseVector]:
        """
        Generate SPLADE sparse vectors using FastEmbed.
        Falls back to empty sparse vectors if model unavailable.
        """
        if not self._sparse_model:
            return [qmodels.SparseVector(indices=[], values=[]) for _ in texts]

        try:
            embeddings = list(self._sparse_model.embed(texts))
            result = []
            for emb in embeddings:
                # FastEmbed SparseEmbedding has .indices and .values attributes
                indices = emb.indices.tolist() if hasattr(emb.indices, "tolist") else list(emb.indices)
                values = emb.values.tolist() if hasattr(emb.values, "tolist") else list(emb.values)
                result.append(qmodels.SparseVector(indices=indices, values=values))
            return result
        except Exception as exc:
            log.error("sparse_embedding_failed", error=str(exc))
            return [qmodels.SparseVector(indices=[], values=[]) for _ in texts]

    def _chunk_to_payload(self, chunk: LegalChunk) -> dict:
        """Serialize a LegalChunk into a Qdrant payload dict."""
        return {
            FIELD_LAW_NAME: chunk.law_name,
            FIELD_LAW_NUMBER: chunk.law_number or "",
            FIELD_ARTICLE_NUMBER: chunk.article_number or "",
            FIELD_CHAPTER: chunk.chapter or "",
            FIELD_DATE_ENACTED: chunk.date_published or "",
            FIELD_AMENDMENT_STATUS: chunk.amendment_status,
            FIELD_LEGAL_DOMAIN: chunk.legal_domain,
            FIELD_LANGUAGE: chunk.language,
            FIELD_SOURCE_URL: chunk.source_url,
            FIELD_OG_REFERENCE: chunk.official_gazette_ref or "",
            FIELD_CHUNK_INDEX: chunk.chunk_index,
            FIELD_TOTAL_CHUNKS: chunk.total_chunks,
            FIELD_TEXT: chunk.text,
            FIELD_DOCUMENT_HASH: chunk.document_hash,
        }

    async def upsert_chunks(self, chunks: list[LegalChunk]) -> list[str]:
        """
        Embed and upsert a list of LegalChunks. Returns list of upserted IDs.
        Processes in batches to stay within API rate limits.
        """
        if not chunks:
            return []

        upserted_ids: list[str] = []
        client = get_qdrant_client()

        for batch_start in range(0, len(chunks), _EMBED_BATCH_SIZE):
            batch = chunks[batch_start : batch_start + _EMBED_BATCH_SIZE]
            texts = [c.text for c in batch]

            log.info(
                "embedder_batch_start",
                batch_start=batch_start,
                batch_size=len(batch),
            )

            # Compute dense and sparse embeddings concurrently
            dense_embeddings, sparse_embeddings = await asyncio.gather(
                self._embed_dense_batch(texts),
                asyncio.get_event_loop().run_in_executor(
                    None, self._embed_sparse_batch, texts
                ),
            )

            points = [
                qmodels.PointStruct(
                    id=chunk.chunk_id,
                    vector={
                        DENSE_VECTOR: dense_vec,
                        SPARSE_VECTOR: sparse_vec.model_dump(),
                    },
                    payload=self._chunk_to_payload(chunk),
                )
                for chunk, dense_vec, sparse_vec in zip(
                    batch, dense_embeddings, sparse_embeddings
                )
            ]

            try:
                await client.upsert(
                    collection_name=settings.qdrant_collection,
                    points=points,
                    wait=True,
                )
                upserted_ids.extend(c.chunk_id for c in batch)
                log.info("embedder_batch_upserted", count=len(batch))
            except Exception as exc:
                raise VectorStoreError(
                    f"Qdrant upsert failed at batch {batch_start}: {exc}"
                ) from exc

        return upserted_ids
