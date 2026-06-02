#!/usr/bin/env python3
"""
Migrate 996 already-embedded laws from the legacy scraper_state.db into the
production ingestion_tracker.db so the new pipeline never re-embeds them.

WHAT IT DOES
────────────
1. Reads every row with status='embedded' from:
       data/gazette_scrape/scraper_state.db  (embeddings + downloads + laws tables)
2. For each row, reads the PDF from disk and recomputes the canonical hash:
       SHA-256(f"{url}:{file_bytes}")
   This matches exactly what IngestionTracker.compute_document_hash() produces,
   so the running pipeline will treat these as already-processed and skip them.
3. Inserts an IngestionRecord(status=COMPLETED) into ingestion_tracker.db.
   Idempotent: records already present are silently skipped.

USAGE
─────
    # Preview without writing
    python scripts/migrate_tracker.py --dry-run

    # Execute migration
    python scripts/migrate_tracker.py

    # Re-run safely — duplicate records are skipped automatically
    python scripts/migrate_tracker.py

EXPECTED OUTPUT
───────────────
    Found 996 embedded laws in scraper_state.db
    Migrating ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100% 0:02:30
    ✓ Migrated : 996
    ✓ Skipped  : 0  (already existed)
    ✗ Errors   : 0  (PDF not found or DB error)
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

# Ensure src/ is importable when running from project root
_PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

OLD_DB = _PROJECT_ROOT / "data" / "gazette_scrape" / "scraper_state.db"
PDF_ROOT = _PROJECT_ROOT / "data" / "storage" / "raw"


def _compute_new_hash(url: str, pdf_path: Path) -> str | None:
    """Recompute hash using the new IngestionTracker format: SHA-256(url:bytes)."""
    if not pdf_path.exists():
        return None
    content = pdf_path.read_bytes()
    return hashlib.sha256(f"{url}:{content}".encode()).hexdigest()


def _find_pdf(file_path_str: str | None, act_id: str) -> Path | None:
    """
    Resolve the PDF path from the downloads.file_path column.
    Falls back to searching PDF_ROOT recursively if the stored path is missing
    or points to a file that no longer exists.
    """
    if file_path_str:
        candidate = Path(file_path_str)
        if not candidate.is_absolute():
            candidate = _PROJECT_ROOT / candidate
        if candidate.exists():
            return candidate

    # Fallback: search by act_id in all year subdirectories
    for year_dir in PDF_ROOT.iterdir():
        if not year_dir.is_dir():
            continue
        guess = year_dir / f"{act_id}.pdf"
        if guess.exists():
            return guess

    return None


async def _migrate(dry_run: bool) -> None:
    import sqlite3

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from src.db.tracker import Base, IngestionRecord, IngestionStatus

    if not OLD_DB.exists():
        print(f"ERROR: Old tracker database not found at {OLD_DB}")
        sys.exit(1)

    # ── Read legacy records ───────────────────────────────────────────────────
    old_conn = sqlite3.connect(str(OLD_DB))
    old_conn.row_factory = sqlite3.Row
    cur = old_conn.cursor()
    cur.execute("""
        SELECT
            e.law_id      AS act_id,
            e.qdrant_ids,
            e.chunk_count,
            e.embedded_at,
            d.detail_url  AS url,
            d.file_path,
            l.title       AS law_name,
            l.act_number  AS law_number
        FROM embeddings e
        JOIN downloads d ON e.law_id = d.act_id
        JOIN laws      l ON e.law_id = l.act_id
        WHERE e.status = 'embedded'
        ORDER BY e.embedded_at ASC
    """)
    rows = cur.fetchall()
    old_conn.close()

    total = len(rows)
    print(f"Found {total} embedded laws in scraper_state.db")

    if dry_run:
        print("[DRY RUN] Showing first 5 rows that would be migrated:\n")
        for row in rows[:5]:
            pdf = _find_pdf(row["file_path"], row["act_id"])
            h = _compute_new_hash(row["url"], pdf) if pdf else None
            print(
                f"  act_id={row['act_id']:<8}  "
                f"url={row['url'][:55]:55}  "
                f"pdf={'OK' if pdf else 'MISSING':7}  "
                f"hash={h[:16] + '...' if h else 'N/A'}"
            )
        print(f"\n[DRY RUN] Would process {total} rows. Run without --dry-run to execute.")
        return

    # ── Set up new DB ─────────────────────────────────────────────────────────
    new_db_url = f"sqlite+aiosqlite:///{_PROJECT_ROOT / 'data' / 'ingestion_tracker.db'}"
    engine = create_async_engine(new_db_url, echo=False)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # ── Migrate rows ──────────────────────────────────────────────────────────
    migrated = skipped = errors = 0
    error_details: list[str] = []

    for i, row in enumerate(rows, 1):
        act_id: str = str(row["act_id"])
        url: str = row["url"] or ""
        file_path_str: str = row["file_path"] or ""
        law_name: str = (row["law_name"] or "")[:500]
        law_number: str = (row["law_number"] or "")[:50]
        qdrant_ids_raw: str = row["qdrant_ids"] or "[]"
        embedded_at: str = row["embedded_at"] or ""

        # Resolve & hash PDF
        pdf_path = _find_pdf(file_path_str, act_id)
        if pdf_path is None:
            msg = f"act_id={act_id}: PDF not found (stored path={file_path_str!r})"
            error_details.append(msg)
            errors += 1
            sys.stdout.write(f"\r[{i}/{total}] SKIP (no PDF) act_id={act_id}      ")
            sys.stdout.flush()
            continue

        doc_hash = _compute_new_hash(url, pdf_path)
        if doc_hash is None:
            msg = f"act_id={act_id}: failed to compute hash"
            error_details.append(msg)
            errors += 1
            continue

        try:
            async with session_factory() as session:
                existing = await session.execute(
                    select(IngestionRecord).where(IngestionRecord.document_hash == doc_hash)
                )
                if existing.scalar_one_or_none() is not None:
                    skipped += 1
                    sys.stdout.write(f"\r[{i}/{total}] SKIP (exists) act_id={act_id}      ")
                    sys.stdout.flush()
                    continue

                try:
                    ts = datetime.fromisoformat(embedded_at.replace("Z", "+00:00"))
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                except Exception:
                    ts = datetime.now(timezone.utc)

                record = IngestionRecord(
                    document_hash=doc_hash,
                    source_url=url,
                    law_name=law_name or None,
                    law_number=law_number or None,
                    status=IngestionStatus.COMPLETED,
                    qdrant_ids=qdrant_ids_raw,
                    created_at=ts,
                    updated_at=ts,
                )
                session.add(record)
                await session.commit()
                migrated += 1
                sys.stdout.write(f"\r[{i}/{total}] OK act_id={act_id}      ")
                sys.stdout.flush()

        except Exception as exc:
            msg = f"act_id={act_id}: DB error — {exc}"
            error_details.append(msg)
            errors += 1

    await engine.dispose()

    print(f"\n\nMigration complete:")
    print(f"  ✓ Migrated : {migrated}")
    print(f"  ✓ Skipped  : {skipped}  (already existed in ingestion_tracker.db)")
    print(f"  ✗ Errors   : {errors}   (PDF not found or DB error)")

    if error_details:
        print("\nError details:")
        for detail in error_details[:20]:
            print(f"  • {detail}")
        if len(error_details) > 20:
            print(f"  … and {len(error_details) - 20} more")

    if migrated > 0:
        print(
            f"\n✓ ingestion_tracker.db now has {migrated + skipped} COMPLETED records.\n"
            "  The ingestion pipeline will skip these laws on its next run."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Migrate embedded laws from scraper_state.db → ingestion_tracker.db"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be migrated without writing to the database",
    )
    args = parser.parse_args()
    asyncio.run(_migrate(dry_run=args.dry_run))
