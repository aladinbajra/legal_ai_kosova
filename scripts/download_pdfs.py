#!/usr/bin/env python3
"""
Kosovo Official Gazette — Bulk PDF Downloader
===============================================
Reads laws_dataset.json (1 040 laws), downloads the Albanian-language
PDF for each one and saves it to:
  data/storage/raw/<year>/<act_id>_<safe_title>.pdf

PDF retrieval flow (2 requests per law, no browser needed):
  1. GET  ActDocumentDetail.aspx?ActID=<id>   → get VIEWSTATE
  2. POST same URL + imgPDF.x=1 + imgPDF.y=1 → receive PDF binary

Concurrency: asyncio.Semaphore(WORKERS) — polite but fast.
Resumable:   skips act_ids whose PDF already exists on disk.
Tracking:    writes download_status.json after every law.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import time
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
from bs4 import BeautifulSoup

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR    = Path(__file__).parent.parent
DATA_DIR    = BASE_DIR / "data"
DATASET     = DATA_DIR / "gazette_scrape" / "laws_dataset.json"
STATUS_FILE = DATA_DIR / "gazette_scrape" / "download_status.json"
RAW_DIR     = DATA_DIR / "storage" / "raw"

BASE_URL    = "https://gzk.rks-gov.net"
DOC_URL     = BASE_URL + "/ActDocumentDetail.aspx?ActID={act_id}"

# ── Config ────────────────────────────────────────────────────────────────────
WORKERS         = 5      # concurrent downloads
DELAY_S         = 0.3    # seconds between requests per worker
REQUEST_TIMEOUT = 45     # seconds per HTTP call
MIN_PDF_BYTES   = 1_024  # 1 KB minimum — reject HTML error pages served as PDF
MAX_PDF_BYTES   = 100 * 1024 * 1024   # 100 MB sanity ceiling

# ── Status ────────────────────────────────────────────────────────────────────
@dataclass
class DownloadResult:
    act_id:        str
    status:        str          # ok | failed | skipped | no_pdf
    file_path:     str = ""
    sha256:        str = ""
    size_bytes:    int = 0
    error:         str = ""
    downloaded_at: str = ""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _safe_filename(title: str, max_len: int = 80) -> str:
    """Turn a law title into a safe filesystem slug."""
    s = re.sub(r'[^\w\s-]', '', title.upper())
    s = re.sub(r'[\s_]+', '_', s).strip('_')
    return s[:max_len]

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _is_valid_pdf(data: bytes) -> bool:
    return (
        data[:5] == b"%PDF-"
        and MIN_PDF_BYTES <= len(data) <= MAX_PDF_BYTES
    )

def _extract_viewstate(content: bytes) -> dict[str, str]:
    soup = BeautifulSoup(content, "lxml")
    fields = {}
    for fid in ("__VIEWSTATE", "__VIEWSTATEGENERATOR",
                "__PREVIOUSPAGE", "__EVENTVALIDATION"):
        tag = soup.find("input", {"id": fid})
        if tag:
            fields[fid] = tag.get("value", "")
    return fields


# ── Per-law download ──────────────────────────────────────────────────────────

async def _download_one(
    law: dict,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    done: list[DownloadResult],
    lock: asyncio.Lock,
    stats: dict,
) -> None:
    act_id    = law["act_id"]
    title     = law["title"]
    year      = law["date_iso"][:4] if law.get("date_iso") else "unknown"
    safe_name = _safe_filename(title)
    out_dir   = RAW_DIR / year
    out_path  = out_dir / f"{act_id}_{safe_name}.pdf"

    # Idempotency — skip if already downloaded
    if out_path.exists() and out_path.stat().st_size > MIN_PDF_BYTES:
        result = DownloadResult(
            act_id=act_id, status="skipped",
            file_path=str(out_path), size_bytes=out_path.stat().st_size,
        )
        async with lock:
            done.append(result)
            stats["skipped"] += 1
        return

    async with semaphore:
        url = DOC_URL.format(act_id=act_id)
        try:
            # ── Step 1: GET → collect VIEWSTATE ──────────────────────────────
            r1 = await client.get(url)
            r1.raise_for_status()
            vs = _extract_viewstate(r1.content)

            await asyncio.sleep(DELAY_S)

            # ── Step 2: POST → stream PDF ─────────────────────────────────────
            form = {
                **vs,
                "ctl00$MainContent$imgPDF.x": "1",
                "ctl00$MainContent$imgPDF.y": "1",
            }
            r2 = await client.post(url, data=form)
            r2.raise_for_status()

            pdf_data = r2.content
            ct = r2.headers.get("content-type", "")

            if "pdf" not in ct.lower() or not _is_valid_pdf(pdf_data):
                result = DownloadResult(
                    act_id=act_id, status="no_pdf",
                    error=f"content-type={ct} size={len(pdf_data)}",
                )
                async with lock:
                    done.append(result)
                    stats["no_pdf"] += 1
                return

            # ── Save to disk ──────────────────────────────────────────────────
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(pdf_data)

            result = DownloadResult(
                act_id=act_id,
                status="ok",
                file_path=str(out_path),
                sha256=_sha256(pdf_data),
                size_bytes=len(pdf_data),
                downloaded_at=datetime.now(timezone.utc).isoformat(),
            )
            async with lock:
                done.append(result)
                stats["ok"] += 1

        except Exception as exc:
            result = DownloadResult(
                act_id=act_id, status="failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            async with lock:
                done.append(result)
                stats["failed"] += 1


# ── Progress printer ──────────────────────────────────────────────────────────

def _print_progress(stats: dict, total: int, elapsed: float) -> None:
    done = stats["ok"] + stats["skipped"] + stats["no_pdf"] + stats["failed"]
    pct  = done / total * 100 if total else 0
    bar  = "#" * int(pct / 2)
    pad  = "." * (50 - len(bar))
    rate = done / elapsed if elapsed > 0 else 0
    eta  = (total - done) / rate if rate > 0 else 0
    print(
        f"\r[{bar}{pad}] {done}/{total} ({pct:.0f}%)  "
        f"ok={stats['ok']}  skip={stats['skipped']}  "
        f"fail={stats['failed']}  no_pdf={stats['no_pdf']}  "
        f"rate={rate:.1f}/s  ETA={eta:.0f}s   ",
        end="", flush=True,
    )


# ── Main ──────────────────────────────────────────────────────────────────────

async def run() -> None:
    if not DATASET.exists():
        print(f"ERROR: {DATASET} not found. Run scrape_dataset.py first.")
        sys.exit(1)

    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    laws    = dataset["laws"]
    total   = len(laws)
    print(f"Kosovo PDF Downloader")
    print(f"Laws to process : {total}")
    print(f"Output directory: {RAW_DIR}")
    print(f"Workers         : {WORKERS}")
    print(f"Delay/worker    : {DELAY_S}s")
    print()

    RAW_DIR.mkdir(parents=True, exist_ok=True)

    # Load existing status for resume support
    existing: dict[str, dict] = {}
    if STATUS_FILE.exists():
        try:
            old = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            existing = {r["act_id"]: r for r in old.get("results", [])}
            print(f"Resuming — {len(existing)} previously recorded results loaded.")
        except Exception:
            pass

    done:  list[DownloadResult] = []
    lock   = asyncio.Lock()
    stats  = {"ok": 0, "skipped": 0, "failed": 0, "no_pdf": 0}

    # Pre-populate done list with existing successful downloads
    already_done_ids: set[str] = set()
    for rec in existing.values():
        if rec.get("status") in ("ok", "skipped"):
            fp = rec.get("file_path","")
            if fp and Path(fp).exists():
                done.append(DownloadResult(**{k: rec.get(k,"") for k in DownloadResult.__dataclass_fields__}))
                already_done_ids.add(rec["act_id"])
                stats["skipped"] += 1

    pending = [l for l in laws if l["act_id"] not in already_done_ids]
    print(f"Pending downloads: {len(pending)}")
    print()

    semaphore = asyncio.Semaphore(WORKERS)
    t0        = time.time()

    limits  = httpx.Limits(max_connections=WORKERS + 2, max_keepalive_connections=WORKERS)
    headers = {
        "User-Agent":      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "sq,en;q=0.9",
        "Referer":         "https://gzk.rks-gov.net/LawInForceList.aspx",
    }

    async with httpx.AsyncClient(
        verify=False,
        follow_redirects=True,
        timeout=REQUEST_TIMEOUT,
        limits=limits,
        headers=headers,
    ) as client:
        # Fire all tasks
        tasks = [
            asyncio.create_task(
                _download_one(law, client, semaphore, done, lock, stats)
            )
            for law in pending
        ]

        # Progress loop — print every 2 seconds while tasks run
        while tasks:
            finished = [t for t in tasks if t.done()]
            tasks    = [t for t in tasks if not t.done()]
            _print_progress(stats, total, time.time() - t0)
            if tasks:
                await asyncio.sleep(2)

        # Final drain
        await asyncio.gather(*tasks, return_exceptions=True)

    elapsed = time.time() - t0
    _print_progress(stats, total, elapsed)
    print()

    # ── Save status file ──────────────────────────────────────────────────────
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    status_payload = {
        "run_at":  datetime.now(timezone.utc).isoformat(),
        "total":   total,
        "stats":   stats,
        "results": [asdict(r) for r in done],
    }
    STATUS_FILE.write_text(
        json.dumps(status_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # ── Summary ───────────────────────────────────────────────────────────────
    total_mb = sum(r.size_bytes for r in done if r.status == "ok") / (1024 * 1024)
    print()
    print("=" * 55)
    print(f"  Downloaded OK  : {stats['ok']}")
    print(f"  Skipped        : {stats['skipped']}")
    print(f"  No PDF found   : {stats['no_pdf']}")
    print(f"  Failed         : {stats['failed']}")
    print(f"  Total size     : {total_mb:.1f} MB")
    print(f"  Elapsed        : {elapsed:.0f}s ({elapsed/60:.1f} min)")
    print(f"  Status saved   : {STATUS_FILE}")
    print("=" * 55)

    if stats["failed"]:
        failed_ids = [r.act_id for r in done if r.status == "failed"]
        print(f"\nFailed IDs: {failed_ids[:20]}")


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    asyncio.run(run())
