"""
One-shot backfill for PDFs left in 'requires_ocr' state by the old ingestion
pipeline. Those are ratification laws with image-heavy treaty appendices;
their short legal articles are digital text that PyMuPDF extracts cleanly.

Run from project root:
    python scripts/ingest_ocr_backfill.py
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core.observability import configure_structlog, get_logger
from src.db.tracker import IngestionTracker, compute_document_hash, init_db
from src.ingestion.chunker import LegalChunker
from src.ingestion.embedder import LegalEmbedder
from src.ingestion.parser import ParsedDocument, _clean_legal_text
from src.ingestion.scraper import ScrapedDocument

configure_structlog()
log = get_logger(__name__)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

_LAW_NUMBER_RE = re.compile(
    r"(?:LIGJI|Ligji|Law|Zakon)\s*NR\.?\s*([\w/\-]+)",
    re.IGNORECASE,
)

OLD_DB = "data/gazette_scrape/scraper_state.db"


def get_ocr_files() -> list[dict]:
    con = sqlite3.connect(OLD_DB)
    cur = con.cursor()
    cur.execute("""
        SELECT l.act_id, l.title, l.act_number, l.date_iso, l.detail_url,
               d.file_path, d.size_bytes
        FROM embeddings e
        JOIN laws l ON e.law_id = l.act_id
        LEFT JOIN downloads d ON d.act_id = l.act_id
        WHERE e.status = 'requires_ocr'
        ORDER BY COALESCE(d.size_bytes, 0) ASC
    """)
    rows = cur.fetchall()
    con.close()

    files = []
    for act_id, title, act_number, date_iso, detail_url, file_path, size_bytes in rows:
        if file_path is None:
            log.warning("no_download_row", act_id=act_id, title=(title or "")[:60])
            continue

        law_number = act_number
        if not law_number:
            m = _LAW_NUMBER_RE.search(title or "")
            if m:
                law_number = m.group(1)

        files.append({
            "act_id": act_id,
            "title": (title or f"Law {act_id}").strip(),
            "law_number": law_number,
            "date_iso": date_iso,
            "detail_url": detail_url or f"https://gzk.rks-gov.net/ActDetail.aspx?ActID={act_id}",
            "file_path": file_path,
            "size_bytes": size_bytes or 0,
        })
    return files


def mark_old_db_embedded(act_ids: list[str]) -> None:
    if not act_ids:
        return
    con = sqlite3.connect(OLD_DB)
    cur = con.cursor()
    placeholders = ",".join("?" * len(act_ids))
    cur.execute(
        f"UPDATE embeddings SET status='embedded' WHERE law_id IN ({placeholders})",
        act_ids,
    )
    con.commit()
    if cur.rowcount != len(act_ids):
        log.warning("mark_embedded_partial", expected=len(act_ids), updated=cur.rowcount)
    con.close()


def _parse_from_path(path: Path, scraped_doc: ScrapedDocument) -> ParsedDocument:
    import re as _re
    import fitz

    doc = fitz.open(str(path))
    pages_text: list[str] = []
    for page in doc:
        t = page.get_text("text")
        if t.strip():
            pages_text.append(t)
    doc.close()

    markdown_text = _clean_legal_text("\n\n".join(pages_text))
    raw_text = _re.sub(r"[#*`_\[\]\(\)>~]", "", markdown_text)

    return ParsedDocument(
        source_url=scraped_doc.source_url,
        law_name=scraped_doc.law_name,
        law_number=scraped_doc.law_number,
        gazette_reference=scraped_doc.gazette_reference,
        date_published=scraped_doc.date_published.isoformat() if scraped_doc.date_published else None,
        legal_domain=scraped_doc.legal_domain or "general",
        language=scraped_doc.language,
        markdown_text=markdown_text,
        raw_text=raw_text,
    )


async def process_one(
    file_info: dict,
    chunker: LegalChunker,
    embedder: LegalEmbedder,
    tracker: IngestionTracker,
) -> bool:
    path = Path(file_info["file_path"])
    if not path.exists():
        log.error("file_not_found", path=str(path))
        return False

    content = path.read_bytes()
    source_url = file_info["detail_url"]
    doc_hash = compute_document_hash(source_url, content)

    if await tracker.is_already_processed(doc_hash):
        log.info("already_processed_skipping", act_id=file_info["act_id"])
        return True

    date_published = None
    if file_info["date_iso"]:
        try:
            date_published = date.fromisoformat(file_info["date_iso"])
        except ValueError:
            pass

    scraped_doc = ScrapedDocument(
        source_url=source_url,
        content=content,
        content_type="pdf",
        law_name=file_info["title"],
        law_number=file_info["law_number"],
        gazette_reference=None,
        date_published=date_published,
        legal_domain="general",
        language="sq",
    )

    try:
        await tracker.create_record(
            document_hash=doc_hash,
            source_url=source_url,
            law_name=file_info["title"],
            law_number=file_info["law_number"],
        )
    except Exception:
        pass  # already exists from a prior partial run

    loop = asyncio.get_running_loop()
    try:
        parsed_doc = await loop.run_in_executor(None, _parse_from_path, path, scraped_doc)
    except Exception as exc:
        log.error("parse_failed", act_id=file_info["act_id"], error=str(exc)[:200])
        await tracker.mark_failed(doc_hash, str(exc))
        return False

    chunks = chunker.chunk(parsed_doc, doc_hash)
    if not chunks:
        msg = "Chunker produced 0 chunks"
        log.error("no_chunks", act_id=file_info["act_id"])
        await tracker.mark_failed(doc_hash, msg)
        return False

    try:
        upserted_ids = await embedder.upsert_chunks(chunks)
        await tracker.mark_completed(doc_hash, upserted_ids)
        log.info("ingested", act_id=file_info["act_id"], chunks=len(upserted_ids))
        return True
    except Exception as exc:
        log.error("embed_failed", act_id=file_info["act_id"], error=str(exc)[:200])
        await tracker.mark_failed(doc_hash, str(exc))
        return False


async def main() -> None:
    await init_db()

    files = get_ocr_files()
    print(f"\nFound {len(files)} files with requires_ocr status\n")

    if not files:
        print("Nothing to do.")
        return

    chunker = LegalChunker()
    embedder = LegalEmbedder()
    tracker = IngestionTracker()

    succeeded: list[str] = []
    failed: list[str] = []

    for i, f in enumerate(files, 1):
        size_mb = f["size_bytes"] / 1_000_000
        print(f"[{i:2d}/{len(files)}] act_id={f['act_id']}  {size_mb:.1f} MB")
        print(f"        {f['title'][:90]}")

        ok = await process_one(f, chunker, embedder, tracker)
        if ok:
            succeeded.append(f["act_id"])
            print("        + done")
        else:
            failed.append(f["act_id"])
            print("        ! failed")

    mark_old_db_embedded(succeeded)

    print(f"\n{'='*50}")
    print(f"  Succeeded : {len(succeeded)}")
    print(f"  Failed    : {len(failed)}")
    if failed:
        print(f"  Failed IDs: {failed}")


if __name__ == "__main__":
    asyncio.run(main())
