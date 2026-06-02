"""Qdrant collection bootstrap and client factory."""
from __future__ import annotations

from functools import lru_cache
from typing import Optional

from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qmodels

from src.core.config import settings
from src.core.observability import get_logger

log = get_logger(__name__)

# Collection payload field names — centralised to avoid magic strings
FIELD_LAW_NAME = "law_name"
FIELD_LAW_NUMBER = "law_number"
FIELD_ARTICLE_NUMBER = "article_number"
FIELD_ARTICLE_TITLE = "article_title"
FIELD_CHAPTER = "chapter"
FIELD_DATE_ENACTED = "date_enacted"
FIELD_AMENDMENT_STATUS = "amendment_status"
FIELD_LEGAL_DOMAIN = "legal_domain"
FIELD_LANGUAGE = "language"
FIELD_SOURCE_URL = "source_url"
FIELD_OG_REFERENCE = "official_gazette_ref"
FIELD_CHUNK_INDEX = "chunk_index"
FIELD_TOTAL_CHUNKS = "total_chunks"
FIELD_TEXT = "text"
FIELD_DOCUMENT_HASH = "document_hash"

DENSE_VECTOR = "dense"
SPARSE_VECTOR = "sparse"


@lru_cache(maxsize=1)
def get_qdrant_client() -> AsyncQdrantClient:
    return AsyncQdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key or None,
        timeout=30,
    )


async def ensure_collection_exists() -> None:
    """Idempotently create the Qdrant collection with hybrid vector config."""
    client = get_qdrant_client()

    collections = await client.get_collections()
    existing = {c.name for c in collections.collections}

    if settings.qdrant_collection in existing:
        log.info("qdrant_collection_exists", collection=settings.qdrant_collection)
        return

    log.info("qdrant_creating_collection", collection=settings.qdrant_collection)

    await client.create_collection(
        collection_name=settings.qdrant_collection,
        vectors_config={
            DENSE_VECTOR: qmodels.VectorParams(
                size=settings.openai_embedding_dimensions,
                distance=qmodels.Distance.COSINE,
                on_disk=False,
            ),
        },
        sparse_vectors_config={
            SPARSE_VECTOR: qmodels.SparseVectorParams(
                index=qmodels.SparseIndexParams(on_disk=False),
            ),
        },
        optimizers_config=qmodels.OptimizersConfigDiff(
            indexing_threshold=20_000,
        ),
        hnsw_config=qmodels.HnswConfigDiff(
            m=16,
            ef_construct=100,
        ),
    )

    # Create payload indexes for fast metadata filtering
    indexed_fields = [
        (FIELD_LAW_NAME, qmodels.PayloadSchemaType.KEYWORD),
        (FIELD_DATE_ENACTED, qmodels.PayloadSchemaType.KEYWORD),
        (FIELD_AMENDMENT_STATUS, qmodels.PayloadSchemaType.KEYWORD),
        (FIELD_LEGAL_DOMAIN, qmodels.PayloadSchemaType.KEYWORD),
        (FIELD_LANGUAGE, qmodels.PayloadSchemaType.KEYWORD),
        (FIELD_DOCUMENT_HASH, qmodels.PayloadSchemaType.KEYWORD),
    ]

    for field_name, schema_type in indexed_fields:
        await client.create_payload_index(
            collection_name=settings.qdrant_collection,
            field_name=field_name,
            field_schema=schema_type,
        )

    log.info("qdrant_collection_created", collection=settings.qdrant_collection)
