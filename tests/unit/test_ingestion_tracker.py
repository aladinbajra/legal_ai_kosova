"""
Unit tests for IngestionTracker — the SQLite-backed idempotency layer.

Tests cover:
  - compute_document_hash()    — determinism and sensitivity
  - is_already_processed()     — idempotency gate
  - create_record()            — initial insert
  - mark_completed()           — status transition PROCESSING → COMPLETED
  - mark_failed()              — status transition PROCESSING → FAILED
  - get_all_records()          — ordering and limit

WHY THESE TESTS MATTER
────────────────────────
The tracker is the idempotency contract for the entire ingestion pipeline.
A bug here means 996 laws could be re-embedded on every scheduled run,
generating thousands of duplicate Qdrant points and burning OpenAI budget.
These tests run against a real SQLite file (not mocked) to catch SQL issues.
"""
from __future__ import annotations

import hashlib

import pytest

from src.db.tracker import IngestionStatus, compute_document_hash


# ═══════════════════════════════════════════════════════════════════════════════
# compute_document_hash()
# ═══════════════════════════════════════════════════════════════════════════════

class TestComputeDocumentHash:
    def test_deterministic(self):
        url = "https://gzk.rks-gov.net/ActDetail.aspx?ActID=51763"
        content = b"Ligji Nr. 08/L-066 per ndarjet buxhetore..."
        h1 = compute_document_hash(url, content)
        h2 = compute_document_hash(url, content)
        assert h1 == h2

    def test_returns_sha256_hex(self):
        h = compute_document_hash("https://example.com", b"content")
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)

    def test_different_urls_produce_different_hashes(self):
        content = b"same content"
        h1 = compute_document_hash("https://example.com/law1", content)
        h2 = compute_document_hash("https://example.com/law2", content)
        assert h1 != h2

    def test_different_content_produces_different_hashes(self):
        url = "https://example.com/same-url"
        h1 = compute_document_hash(url, b"version 1")
        h2 = compute_document_hash(url, b"version 2")
        assert h1 != h2

    def test_empty_content_is_valid(self):
        h = compute_document_hash("https://example.com", b"")
        assert len(h) == 64

    def test_matches_manual_sha256(self):
        url = "https://gzk.rks-gov.net/test"
        content = b"test law content"
        expected = hashlib.sha256(f"{url}:{content}".encode()).hexdigest()
        assert compute_document_hash(url, content) == expected


# ═══════════════════════════════════════════════════════════════════════════════
# IngestionTracker — async CRUD tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestIngestionTracker:
    """
    All tests use the `tmp_tracker_db` fixture (conftest.py) which provides
    a fresh SQLite database per test.  No cross-test state.
    """

    # ── is_already_processed() ────────────────────────────────────────────────

    async def test_new_hash_is_not_processed(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        result = await tracker.is_already_processed("nonexistent-hash-abc123")
        assert result is False

    async def test_completed_record_is_processed(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/law1", b"pdf bytes")

        await tracker.create_record(doc_hash, "https://example.com/law1", "Ligji 1", "01/L-001")
        await tracker.mark_completed(doc_hash, ["qdrant-id-1", "qdrant-id-2"])

        assert await tracker.is_already_processed(doc_hash) is True

    async def test_failed_record_is_not_processed(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/law2", b"pdf bytes")

        await tracker.create_record(doc_hash, "https://example.com/law2")
        await tracker.mark_failed(doc_hash, "PDF parse error")

        assert await tracker.is_already_processed(doc_hash) is False

    async def test_processing_record_is_not_yet_processed(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/law3", b"content")

        await tracker.create_record(doc_hash, "https://example.com/law3")
        # Still PROCESSING, not COMPLETED
        assert await tracker.is_already_processed(doc_hash) is False

    # ── create_record() ───────────────────────────────────────────────────────

    async def test_create_record_sets_processing_status(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/new", b"bytes")

        record = await tracker.create_record(
            doc_hash, "https://example.com/new", "Ligji Test", "99/L-999"
        )

        assert record.document_hash == doc_hash
        assert record.source_url == "https://example.com/new"
        assert record.law_name == "Ligji Test"
        assert record.law_number == "99/L-999"
        assert record.status == IngestionStatus.PROCESSING

    async def test_create_record_without_optional_fields(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/minimal", b"bytes")
        record = await tracker.create_record(doc_hash, "https://example.com/minimal")
        assert record.law_name is None
        assert record.law_number is None

    async def test_duplicate_hash_raises_on_create(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/dup", b"content")
        await tracker.create_record(doc_hash, "https://example.com/dup")

        with pytest.raises(Exception):
            # UNIQUE constraint on document_hash should prevent duplicate insert
            await tracker.create_record(doc_hash, "https://example.com/dup")

    # ── mark_completed() ──────────────────────────────────────────────────────

    async def test_mark_completed_updates_status_and_ids(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        url = "https://example.com/completed"
        doc_hash = compute_document_hash(url, b"content")
        await tracker.create_record(doc_hash, url)

        qdrant_ids = ["uuid-1", "uuid-2", "uuid-3"]
        await tracker.mark_completed(doc_hash, qdrant_ids)

        records = await tracker.get_all_records()
        matching = [r for r in records if r.document_hash == doc_hash]
        assert len(matching) == 1
        assert matching[0].status == IngestionStatus.COMPLETED

        import json
        stored_ids = json.loads(matching[0].qdrant_ids)
        assert stored_ids == qdrant_ids

    async def test_mark_completed_makes_record_idempotent(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/idemp", b"bytes")
        await tracker.create_record(doc_hash, "https://example.com/idemp")
        await tracker.mark_completed(doc_hash, ["id-a"])

        # Second pipeline run: should recognise as processed
        assert await tracker.is_already_processed(doc_hash) is True

    # ── mark_failed() ─────────────────────────────────────────────────────────

    async def test_mark_failed_stores_error_message(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/fail", b"bytes")
        await tracker.create_record(doc_hash, "https://example.com/fail")

        error_msg = "Docling: OCR engine returned empty text after 3 retries"
        await tracker.mark_failed(doc_hash, error_msg)

        records = await tracker.get_all_records()
        matching = [r for r in records if r.document_hash == doc_hash]
        assert matching[0].status == IngestionStatus.FAILED
        assert matching[0].error_message == error_msg

    async def test_mark_failed_truncates_long_error(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        doc_hash = compute_document_hash("https://example.com/longerr", b"bytes")
        await tracker.create_record(doc_hash, "https://example.com/longerr")

        long_error = "x" * 5000  # way over the 2000-char limit
        await tracker.mark_failed(doc_hash, long_error)

        records = await tracker.get_all_records()
        matching = [r for r in records if r.document_hash == doc_hash]
        assert len(matching[0].error_message) <= 2000

    # ── get_all_records() ─────────────────────────────────────────────────────

    async def test_get_all_records_empty_db(self, tmp_tracker_db):
        records = await tmp_tracker_db.get_all_records()
        assert records == []

    async def test_get_all_records_returns_most_recent_first(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        for i in range(3):
            dh = compute_document_hash(f"https://example.com/{i}", b"bytes")
            await tracker.create_record(dh, f"https://example.com/{i}", f"Ligji {i}")

        records = await tracker.get_all_records()
        # Should be ordered descending by created_at
        assert len(records) == 3
        # Verify law names come back (order: newest first)
        # Since we insert synchronously the last inserted should be first
        assert records[0].law_name == "Ligji 2"

    async def test_get_all_records_respects_limit(self, tmp_tracker_db):
        tracker = tmp_tracker_db
        for i in range(10):
            dh = compute_document_hash(f"https://example.com/limit/{i}", b"bytes")
            await tracker.create_record(dh, f"https://example.com/limit/{i}")

        records = await tracker.get_all_records(limit=5)
        assert len(records) == 5

    # ── Idempotency E2E scenario ──────────────────────────────────────────────

    async def test_full_idempotency_lifecycle(self, tmp_tracker_db):
        """
        Simulate a complete ingestion pipeline run for one document, then a
        second run that should detect the document as already processed.
        """
        tracker = tmp_tracker_db
        url = "https://gzk.rks-gov.net/ActDetail.aspx?ActID=51763"
        content = b"PDF bytes for Ligji Nr. 08/L-066"
        doc_hash = compute_document_hash(url, content)

        # First run: not processed → create → process → complete
        assert await tracker.is_already_processed(doc_hash) is False
        await tracker.create_record(doc_hash, url, "Ligji Nr. 08/L-066", "08/L-066")
        await tracker.mark_completed(doc_hash, ["qdrant-abc-123"])

        # Second run: same URL + same content bytes → same hash → already done
        same_hash = compute_document_hash(url, content)
        assert same_hash == doc_hash
        assert await tracker.is_already_processed(same_hash) is True
