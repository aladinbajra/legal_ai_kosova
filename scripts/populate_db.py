#!/usr/bin/env python3
"""
Bridge: JSON → scraper_state.db
================================
Reads laws_dataset.json (law metadata) and download_status.json (PDF paths + hashes)
and populates the scraper_state.db SQLite database that run_ingestion.py expects.

Run once after download_pdfs.py completes:
    python scripts/populate_db.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR     = Path(__file__).parent.parent
DATA_DIR     = BASE_DIR / "data" / "gazette_scrape"
LAWS_JSON    = DATA_DIR / "laws_dataset.json"
STATUS_JSON  = DATA_DIR / "download_status.json"
DB_PATH      = DATA_DIR / "scraper_state.db"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS laws (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            act_id          TEXT    UNIQUE NOT NULL,
            title           TEXT    NOT NULL,
            act_number      TEXT,
            date_published  TEXT,
            date_iso        TEXT,
            gazette_number  TEXT,
            detail_url      TEXT    NOT NULL,
            scraped_at      TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_laws_detail_url ON laws(detail_url);
        CREATE INDEX IF NOT EXISTS idx_laws_act_id     ON laws(act_id);

        CREATE TABLE IF NOT EXISTS downloads (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            act_id      TEXT    UNIQUE NOT NULL,
            detail_url  TEXT    NOT NULL,
            status      TEXT    NOT NULL DEFAULT 'completed',
            file_path   TEXT,
            sha256_hash TEXT,
            size_bytes  INTEGER,
            downloaded_at TEXT,
            created_at  TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_downloads_detail_url ON downloads(detail_url);
        CREATE INDEX IF NOT EXISTS idx_downloads_status     ON downloads(status);

        CREATE TABLE IF NOT EXISTS embeddings (
            law_id      TEXT    PRIMARY KEY,
            sha256_hash TEXT    NOT NULL,
            status      TEXT    NOT NULL DEFAULT 'pending',
            chunk_count INTEGER DEFAULT 0,
            qdrant_ids  TEXT,
            parser_used TEXT,
            error_msg   TEXT,
            embedded_at TEXT,
            updated_at  TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_emb_status ON embeddings(status);

        CREATE TABLE IF NOT EXISTS dead_letters (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            law_id      TEXT    NOT NULL,
            category    TEXT    NOT NULL,
            file_path   TEXT,
            error_msg   TEXT,
            traceback   TEXT,
            created_at  TEXT    NOT NULL
        );
    """)
    conn.commit()


def populate_laws(conn: sqlite3.Connection, laws: list[dict]) -> int:
    inserted = 0
    for law in laws:
        try:
            conn.execute("""
                INSERT OR IGNORE INTO laws
                    (act_id, title, act_number, date_published, date_iso,
                     gazette_number, detail_url, scraped_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                law["act_id"],
                law["title"],
                law.get("act_number", ""),
                law.get("date_published", ""),
                law.get("date_iso", ""),
                law.get("gazette_number", ""),
                law["detail_url"],
                _now(),
            ))
            if conn.execute("SELECT changes()").fetchone()[0]:
                inserted += 1
        except Exception as e:
            print(f"  WARN: Could not insert law {law.get('act_id')}: {e}")
    conn.commit()
    return inserted


def populate_downloads(
    conn: sqlite3.Connection,
    results: list[dict],
    laws_by_act_id: dict[str, dict],
) -> tuple[int, int]:
    inserted = 0
    skipped  = 0
    for rec in results:
        if rec.get("status") != "ok":
            skipped += 1
            continue

        act_id    = rec["act_id"]
        law       = laws_by_act_id.get(act_id)
        if not law:
            print(f"  WARN: act_id {act_id} in download_status but not in laws_dataset — skipping")
            skipped += 1
            continue

        detail_url = law["detail_url"]

        try:
            conn.execute("""
                INSERT OR IGNORE INTO downloads
                    (act_id, detail_url, status, file_path, sha256_hash,
                     size_bytes, downloaded_at, created_at)
                VALUES (?, ?, 'completed', ?, ?, ?, ?, ?)
            """, (
                act_id,
                detail_url,
                rec.get("file_path", ""),
                rec.get("sha256", ""),
                rec.get("size_bytes", 0),
                rec.get("downloaded_at", ""),
                _now(),
            ))
            if conn.execute("SELECT changes()").fetchone()[0]:
                inserted += 1
            else:
                skipped += 1
        except Exception as e:
            print(f"  WARN: Could not insert download for {act_id}: {e}")
            skipped += 1

    conn.commit()
    return inserted, skipped


def main() -> None:
    print("=" * 55)
    print("  Kosovo Legal AI - DB Bridge (JSON -> SQLite)")
    print("=" * 55)

    if not LAWS_JSON.exists():
        print(f"ERROR: {LAWS_JSON} not found. Run scrape_dataset.py first.")
        sys.exit(1)
    if not STATUS_JSON.exists():
        print(f"ERROR: {STATUS_JSON} not found. Run download_pdfs.py first.")
        sys.exit(1)

    print(f"Reading {LAWS_JSON} …")
    laws_data = json.loads(LAWS_JSON.read_text(encoding="utf-8"))
    laws      = laws_data["laws"]
    print(f"  {len(laws)} laws loaded")

    print(f"Reading {STATUS_JSON} …")
    status_data = json.loads(STATUS_JSON.read_text(encoding="utf-8"))
    results     = status_data["results"]
    ok_count    = sum(1 for r in results if r.get("status") == "ok")
    print(f"  {ok_count} successful downloads")

    laws_by_act_id = {str(law["act_id"]): law for law in laws}

    print(f"\nOpening {DB_PATH} …")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    print("Creating schema …")
    create_schema(conn)

    print("Inserting laws …")
    n_laws = populate_laws(conn, laws)
    print(f"  {n_laws} new rows in laws table")

    print("Inserting downloads …")
    n_dl, n_skip = populate_downloads(conn, results, laws_by_act_id)
    print(f"  {n_dl} new rows in downloads table  ({n_skip} skipped)")

    # Verify
    total_laws = conn.execute("SELECT COUNT(*) FROM laws").fetchone()[0]
    total_dl   = conn.execute("SELECT COUNT(*) FROM downloads WHERE status='completed'").fetchone()[0]
    conn.close()

    print()
    print("=" * 55)
    print(f"  laws table      : {total_laws} rows")
    print(f"  downloads table : {total_dl} completed rows")
    print(f"  DB path         : {DB_PATH}")
    print("=" * 55)
    print("\nDone. You can now run:")
    print("  python src/run_ingestion.py --limit 5 --verbose")


if __name__ == "__main__":
    main()
