from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


def _make_old_db(tmp_path: Path) -> Path:
    db = tmp_path / "scraper_state.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE laws (
            id INTEGER PRIMARY KEY, act_id TEXT UNIQUE, title TEXT,
            act_number TEXT, date_iso TEXT, detail_url TEXT, scraped_at TEXT
        );
        CREATE TABLE downloads (
            id INTEGER PRIMARY KEY, act_id TEXT, detail_url TEXT, status TEXT,
            file_path TEXT, sha256_hash TEXT, size_bytes INTEGER,
            downloaded_at TEXT, created_at TEXT
        );
        CREATE TABLE embeddings (
            law_id TEXT, sha256_hash TEXT, status TEXT, chunk_count INTEGER,
            qdrant_ids TEXT, parser_used TEXT, error_msg TEXT,
            embedded_at TEXT, updated_at TEXT
        );
    """)
    # ACT001: has download, requires_ocr
    con.execute("INSERT INTO laws VALUES (1,'ACT001','Law PER RATIFIKIMIN','01/L-001','2020-01-01','https://gzk.rks-gov.net/ActDetail.aspx?ActID=1',NULL)")
    con.execute("INSERT INTO downloads VALUES (1,'ACT001','https://gzk.rks-gov.net/ActDetail.aspx?ActID=1','downloaded','/data/raw/2020/ACT001.pdf',NULL,1024000,NULL,NULL)")
    con.execute("INSERT INTO embeddings VALUES ('ACT001','abc','requires_ocr',NULL,NULL,NULL,NULL,NULL,NULL)")

    # ACT002: no download row — should be skipped with warning, not crash
    con.execute("INSERT INTO laws VALUES (2,'ACT002','Law 2','02/L-002','2021-03-15','https://gzk.rks-gov.net/ActDetail.aspx?ActID=2',NULL)")
    con.execute("INSERT INTO embeddings VALUES ('ACT002','def','requires_ocr',NULL,NULL,NULL,NULL,NULL,NULL)")

    # ACT003: already embedded — must not appear
    con.execute("INSERT INTO laws VALUES (3,'ACT003','Law 3','03/L-003','2022-01-01','https://gzk.rks-gov.net/ActDetail.aspx?ActID=3',NULL)")
    con.execute("INSERT INTO downloads VALUES (3,'ACT003','https://gzk.rks-gov.net/ActDetail.aspx?ActID=3','downloaded','/data/raw/2022/ACT003.pdf',NULL,512000,NULL,NULL)")
    con.execute("INSERT INTO embeddings VALUES ('ACT003','ghi','embedded',5,NULL,NULL,NULL,NULL,NULL)")

    con.commit()
    con.close()
    return db


class TestGetOcrFiles:
    def test_returns_only_requires_ocr(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        files = mod.get_ocr_files()
        assert "ACT003" not in [f["act_id"] for f in files]

    def test_law_with_download_included(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        assert any(f["act_id"] == "ACT001" for f in mod.get_ocr_files())

    def test_law_without_download_skipped(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        assert not any(f["act_id"] == "ACT002" for f in mod.get_ocr_files())

    def test_file_path_and_metadata_populated(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        f = next(x for x in mod.get_ocr_files() if x["act_id"] == "ACT001")
        assert f["file_path"] == "/data/raw/2020/ACT001.pdf"
        assert f["date_iso"] == "2020-01-01"
        assert f["size_bytes"] == 1024000

    def test_law_number_from_act_number_field(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        f = next(x for x in mod.get_ocr_files() if x["act_id"] == "ACT001")
        assert f["law_number"] == "01/L-001"

    def test_fallback_url_when_detail_url_null(self, tmp_path):
        db = tmp_path / "scraper_state.db"
        con = sqlite3.connect(db)
        con.executescript("""
            CREATE TABLE laws (id INTEGER PRIMARY KEY, act_id TEXT, title TEXT,
                act_number TEXT, date_iso TEXT, detail_url TEXT, scraped_at TEXT);
            CREATE TABLE downloads (id INTEGER PRIMARY KEY, act_id TEXT, detail_url TEXT,
                status TEXT, file_path TEXT, sha256_hash TEXT, size_bytes INTEGER,
                downloaded_at TEXT, created_at TEXT);
            CREATE TABLE embeddings (law_id TEXT, sha256_hash TEXT, status TEXT,
                chunk_count INTEGER, qdrant_ids TEXT, parser_used TEXT, error_msg TEXT,
                embedded_at TEXT, updated_at TEXT);
        """)
        con.execute("INSERT INTO laws VALUES (1,'X001','Some Law',NULL,'2020-01-01',NULL,NULL)")
        con.execute("INSERT INTO downloads VALUES (1,'X001',NULL,'downloaded','/f.pdf',NULL,100,NULL,NULL)")
        con.execute("INSERT INTO embeddings VALUES ('X001','h','requires_ocr',NULL,NULL,NULL,NULL,NULL,NULL)")
        con.commit()
        con.close()

        import scripts.ingest_ocr_backfill as mod
        original = mod.OLD_DB
        mod.OLD_DB = str(db)
        files = mod.get_ocr_files()
        mod.OLD_DB = original
        assert files[0]["detail_url"] == "https://gzk.rks-gov.net/ActDetail.aspx?ActID=X001"


class TestMarkOldDbEmbedded:
    def test_updates_status(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        mod.mark_old_db_embedded(["ACT001"])
        con = sqlite3.connect(db)
        status = con.execute("SELECT status FROM embeddings WHERE law_id='ACT001'").fetchone()[0]
        con.close()
        assert status == "embedded"

    def test_empty_list_is_noop(self, tmp_path, monkeypatch):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        mod.mark_old_db_embedded([])

    def test_partial_rowcount_logs_warning(self, tmp_path, monkeypatch, capsys):
        db = _make_old_db(tmp_path)
        import scripts.ingest_ocr_backfill as mod
        monkeypatch.setattr(mod, "OLD_DB", str(db))
        mod.mark_old_db_embedded(["ACT001", "DOES_NOT_EXIST"])
        assert "mark_embedded_partial" in capsys.readouterr().out


class TestParseFromPath:
    def test_extracts_text_from_digital_pdf(self, tmp_path):
        pytest.importorskip("fitz")
        import fitz
        from datetime import date
        from scripts.ingest_ocr_backfill import _parse_from_path
        from src.ingestion.scraper import ScrapedDocument

        pdf_path = tmp_path / "test.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Neni 1\nParagraph text here.")
        doc.save(str(pdf_path))
        doc.close()

        scraped = ScrapedDocument(
            source_url="https://example.com/law.pdf",
            content=pdf_path.read_bytes(),
            content_type="pdf",
            law_name="Test Law",
            law_number="01/L-001",
            gazette_reference=None,
            date_published=date(2020, 1, 1),
            legal_domain="general",
            language="sq",
        )
        result = _parse_from_path(pdf_path, scraped)
        assert "Neni 1" in result.raw_text or "Neni 1" in result.markdown_text
        assert result.law_name == "Test Law"
        assert result.date_published == "2020-01-01"

    def test_empty_pdf_does_not_raise(self, tmp_path):
        pytest.importorskip("fitz")
        import fitz
        from scripts.ingest_ocr_backfill import _parse_from_path
        from src.ingestion.scraper import ScrapedDocument

        pdf_path = tmp_path / "empty.pdf"
        doc = fitz.open()
        doc.new_page()
        doc.save(str(pdf_path))
        doc.close()

        scraped = ScrapedDocument(
            source_url="https://example.com/empty.pdf",
            content=pdf_path.read_bytes(),
            content_type="pdf",
            law_name="Empty",
            law_number=None,
            gazette_reference=None,
            date_published=None,
            legal_domain="general",
            language="sq",
        )
        result = _parse_from_path(pdf_path, scraped)
        assert result.date_published is None


class TestProcessOneIdempotency:
    @pytest.mark.asyncio
    async def test_already_processed_skips_embedding(self, tmp_tracker_db):
        from scripts.ingest_ocr_backfill import process_one
        from src.ingestion.chunker import LegalChunker
        from src.ingestion.embedder import LegalEmbedder
        from src.db.tracker import compute_document_hash
        import tempfile, os

        fake_content = b"fake pdf content"
        fake_url = "https://gzk.rks-gov.net/ActDetail.aspx?ActID=99999"
        doc_hash = compute_document_hash(fake_url, fake_content)
        await tmp_tracker_db.create_record(doc_hash, fake_url)
        await tmp_tracker_db.mark_completed(doc_hash, ["chunk-1"])

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(fake_content)
            tmp_pdf = f.name

        embedder_mock = MagicMock(spec=LegalEmbedder)
        embedder_mock.upsert_chunks = AsyncMock()

        result = await process_one(
            {"act_id": "99999", "title": "T", "law_number": None, "date_iso": None,
             "detail_url": fake_url, "file_path": tmp_pdf, "size_bytes": len(fake_content)},
            LegalChunker(), embedder_mock, tmp_tracker_db,
        )
        os.unlink(tmp_pdf)
        assert result is True
        embedder_mock.upsert_chunks.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_file_returns_false(self, tmp_tracker_db):
        from scripts.ingest_ocr_backfill import process_one
        from src.ingestion.chunker import LegalChunker
        from src.ingestion.embedder import LegalEmbedder

        embedder_mock = MagicMock(spec=LegalEmbedder)
        embedder_mock.upsert_chunks = AsyncMock()

        result = await process_one(
            {"act_id": "1", "title": "T", "law_number": None, "date_iso": None,
             "detail_url": "https://gzk.rks-gov.net/ActDetail.aspx?ActID=1",
             "file_path": "/does/not/exist.pdf", "size_bytes": 0},
            LegalChunker(), embedder_mock, tmp_tracker_db,
        )
        assert result is False
        embedder_mock.upsert_chunks.assert_not_called()
