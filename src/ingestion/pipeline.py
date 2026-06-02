"""
Ingestion pipeline orchestrator.
Wires together: Scraper → Parser → Chunker → Embedder → Tracker.
Designed to be called from the scheduler or the admin API endpoint.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from src.core.exceptions import DocumentParseError, IngestionError
from src.core.observability import get_logger
from src.db.tracker import IngestionTracker, compute_document_hash
from src.ingestion.chunker import LegalChunker
from src.ingestion.embedder import LegalEmbedder
from src.ingestion.parser import DocumentParser
from src.ingestion.scraper import KosovoGazetteScraper, ScrapedDocument

log = get_logger(__name__)


@dataclass
class PipelineRunResult:
    total_discovered: int = 0
    already_processed: int = 0
    successfully_ingested: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)


class IngestionPipeline:
    """
    End-to-end ingestion pipeline with idempotency guarantees.

    Each document is identified by a SHA-256 hash of (url + content).
    Already-processed documents are skipped (idempotent).
    Failed documents are logged and retried on the next run.
    """

    def __init__(self) -> None:
        self._tracker = IngestionTracker()
        self._parser = DocumentParser()
        self._chunker = LegalChunker()
        self._embedder = LegalEmbedder()

    async def run(
        self,
        since: Optional[date] = None,
        force_reprocess: bool = False,
    ) -> PipelineRunResult:
        """
        Execute a full ingestion run.

        Args:
            since: Only process documents published on or after this date.
                   If None, processes all discoverable documents.
            force_reprocess: If True, re-ingest documents already in the DB.
        """
        result = PipelineRunResult()
        log.info("pipeline_run_start", since=str(since), force=force_reprocess)

        async with KosovoGazetteScraper() as scraper:
            async for scraped_doc in scraper.stream_new_documents(since=since):
                result.total_discovered += 1

                doc_hash = compute_document_hash(scraped_doc.source_url, scraped_doc.content)

                if not force_reprocess:
                    already_done = await self._tracker.is_already_processed(doc_hash)
                    if already_done:
                        log.debug(
                            "pipeline_skip_existing",
                            url=scraped_doc.source_url,
                            hash=doc_hash[:12],
                        )
                        result.already_processed += 1
                        continue

                try:
                    upserted_ids = await self._process_document(scraped_doc, doc_hash)
                    await self._tracker.mark_completed(doc_hash, upserted_ids)
                    result.successfully_ingested += 1
                    log.info(
                        "pipeline_document_ingested",
                        law=scraped_doc.law_name,
                        chunks=len(upserted_ids),
                    )
                except Exception as exc:
                    error_msg = str(exc)
                    log.error(
                        "pipeline_document_failed",
                        url=scraped_doc.source_url,
                        error=error_msg,
                    )
                    await self._tracker.mark_failed(doc_hash, error_msg)
                    result.failed += 1
                    result.errors.append(f"{scraped_doc.source_url}: {error_msg}")

        log.info(
            "pipeline_run_complete",
            discovered=result.total_discovered,
            ingested=result.successfully_ingested,
            skipped=result.already_processed,
            failed=result.failed,
        )
        return result

    async def _process_document(
        self, scraped_doc: ScrapedDocument, doc_hash: str
    ) -> list[str]:
        """
        Parse → Chunk → Embed one document.
        Parser is CPU-bound (Docling), so it runs in a thread pool executor.
        """
        await self._tracker.create_record(
            document_hash=doc_hash,
            source_url=scraped_doc.source_url,
            law_name=scraped_doc.law_name,
            law_number=scraped_doc.law_number,
        )

        # Run Docling (sync, CPU-heavy) in thread pool to avoid blocking event loop
        loop = asyncio.get_running_loop()
        try:
            parsed_doc = await loop.run_in_executor(
                None, self._parser.parse, scraped_doc
            )
        except DocumentParseError as exc:
            raise IngestionError(f"Parse step failed: {exc}") from exc

        chunks = self._chunker.chunk(parsed_doc, doc_hash)

        if not chunks:
            raise IngestionError(
                f"Chunker produced 0 chunks for {scraped_doc.source_url}"
            )

        upserted_ids = await self._embedder.upsert_chunks(chunks)
        return upserted_ids

    async def ingest_single_url(self, url: str) -> PipelineRunResult:
        """
        Ad-hoc ingestion of a single known document URL.
        Used by the admin API for manual sync.
        """
        import httpx
        result = PipelineRunResult()

        async with httpx.AsyncClient(follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            content = resp.content
            ct = resp.headers.get("content-type", "")
            doc_type = "pdf" if "pdf" in ct else "html"

        from src.ingestion.scraper import ScrapedDocument
        scraped = ScrapedDocument(
            source_url=url,
            content=content,
            content_type=doc_type,
            law_name=url.split("/")[-1],
            law_number=None,
            gazette_reference=None,
            date_published=None,
            legal_domain="general",
        )

        doc_hash = compute_document_hash(url, content)
        result.total_discovered = 1

        try:
            upserted_ids = await self._process_document(scraped, doc_hash)
            await self._tracker.mark_completed(doc_hash, upserted_ids)
            result.successfully_ingested = 1
        except Exception as exc:
            await self._tracker.mark_failed(doc_hash, str(exc))
            result.failed = 1
            result.errors.append(str(exc))

        return result
