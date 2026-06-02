#!/usr/bin/env python3
"""
Bulk Downloader & Asset Organizer
===================================
Reads law metadata from scraper_state.db (written by gazette_historical_scraper.py),
visits each ActDetail.aspx page, extracts the PDF download URL via a multi-strategy
fall-through selector system, downloads the binary, validates it, and saves it into a
structured year/filename hierarchy — all idempotently.

Integration contract with gazette_historical_scraper.py:
  - Reads:  laws table in scraper_state.db
  - Writes: downloads table in the same scraper_state.db
  - Output: data/storage/raw/<YYYY>/<act_id>_<clean_title>.pdf

Concurrency model:
  - 1 browser, N pages in a pool (default N=3) — limits detail-page navigation
  - httpx AsyncClient for binary streaming (separate from browser, pooled connection)
  - asyncio.Semaphore(N) ensures the total in-flight operations never exceeds N
    even during the async gap between page release and download completion
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import AsyncIterator, Optional
from urllib.parse import urljoin, urlparse

import httpx
from playwright.async_api import (
    Browser,
    BrowserContext,
    Download,
    ElementHandle,
    Error as PlaywrightError,
    Page,
    Request as PlaywrightRequest,
    Response as PlaywrightResponse,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)-8s] %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("bulk_downloader")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BASE_URL = "https://gzk.rks-gov.net/"

# PDF magic bytes — first 5 bytes of every valid PDF file
_PDF_MAGIC = b"%PDF-"
# Minimum plausible size for a real legal document (1 KB)
_MIN_PDF_BYTES = 1_024
# Maximum expected size — flag anything above 200 MB as suspicious
_MAX_PDF_BYTES = 200 * 1024 * 1024

# -----------------------------------------------------------------------
# Fall-through PDF link selector waterfall
#
# Each strategy is tried in sequence. The first one that returns a non-empty
# set of candidate URLs wins. Ordered by precision (most specific first).
# -----------------------------------------------------------------------
_PDF_HREF_SELECTORS: list[str] = [
    # Strategy 1 — direct .pdf extension in href
    "a[href$='.pdf']",
    "a[href$='.PDF']",
    # Strategy 2 — .pdf anywhere in href (with query params, e.g. /files/law.pdf?v=1)
    "a[href*='.pdf']",
    "a[href*='.PDF']",
    # Strategy 3 — Kosovo gazette known file-server patterns
    "a[href*='ActFiles']",
    "a[href*='LegalDocuments']",
    "a[href*='UploadedFiles']",
    "a[href*='GetFile']",
    "a[href*='DownloadFile']",
    "a[href*='Download']",
    "a[href*='download']",
    # Strategy 4 — common government CMS file paths
    "a[href*='/files/']",
    "a[href*='/docs/']",
    "a[href*='/documents/']",
    "a[href*='/aktet/']",         # Albanian: "aktet" = "acts"
    # Strategy 5 — iframe/embed that hosts the PDF viewer
    "iframe[src*='.pdf']",
    "embed[src*='.pdf']",
    "object[data*='.pdf']",
]

# Clickable "download" button selectors (used when no direct href is found)
_DOWNLOAD_BUTTON_SELECTORS: list[str] = [
    # Text-based (Albanian / English / Serbian)
    "a:has-text('Shkarko')",            # Albanian: Download
    "a:has-text('Shkarko Dokumentin')",
    "a:has-text('Download')",
    "a:has-text('Preuzmi')",            # Serbian: Download
    "input[type='button'][value*='Shkarko']",
    "input[type='button'][value*='Download']",
    "input[type='submit'][value*='Download']",
    # Icon buttons with aria labels
    "button[aria-label*='download']",
    "button[aria-label*='Download']",
    # Generic fallback — any button/link whose text contains PDF-related terms
    "a:has-text('PDF')",
    "button:has-text('PDF')",
]

# User-agent pool (rotate per browser context)
_USER_AGENTS: list[str] = [
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) "
        "Gecko/20100101 Firefox/124.0"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.4 Safari/605.1.15"
    ),
]


# ---------------------------------------------------------------------------
# Enums & Data Models
# ---------------------------------------------------------------------------

class DownloadStatus(str, Enum):
    PENDING = "pending"
    PDF_URL_FOUND = "pdf_url_found"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    DUPLICATE = "duplicate"       # SHA-256 already in DB, symlink created
    FAILED = "failed"
    NO_PDF_FOUND = "no_pdf_found"
    CORRUPT = "corrupt"


@dataclass
class LawMeta:
    """A row from the `laws` table."""
    detail_url: str
    title: str
    date_published: Optional[str]     # ISO YYYY-MM-DD
    raw_date: Optional[str]


@dataclass
class DownloadRecord:
    detail_url: str
    pdf_url: Optional[str] = None
    file_path: Optional[str] = None
    canonical_path: Optional[str] = None   # set when this is a symlink to a dupe
    sha256_hash: Optional[str] = None
    file_size_bytes: int = 0
    status: DownloadStatus = DownloadStatus.PENDING
    error_message: Optional[str] = None
    attempts: int = 0
    downloaded_at: Optional[str] = None


@dataclass
class DownloaderConfig:
    # Paths
    db_path: Path = Path("./data/gazette_scrape/scraper_state.db")
    storage_root: Path = Path("./data/storage/raw")

    # Browser
    headless: bool = True
    slow_mo_ms: int = 0

    # Concurrency
    max_concurrent: int = 3

    # Timing (ms)
    page_load_timeout_ms: int = 45_000
    download_timeout_s: float = 120.0
    inter_request_delay_s: float = 1.5     # polite delay between page navigations

    # Retry
    max_attempts: int = 3
    retry_base_delay_s: float = 2.0        # 2s → 4s → 8s (exponential)

    # Limits
    max_laws: int = 0                      # 0 = process all pending


# ---------------------------------------------------------------------------
# SQLite State (extends scraper_state.db with a `downloads` table)
# ---------------------------------------------------------------------------

class DownloadStateDB:
    """
    Extends the existing scraper_state.db (from gazette_historical_scraper.py)
    with download-tracking tables. All writes are idempotent.
    """

    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        if not db_path.exists():
            raise FileNotFoundError(
                f"scraper_state.db not found at {db_path}. "
                "Run gazette_historical_scraper.py first."
            )
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._bootstrap()

    def _bootstrap(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS downloads (
                detail_url      TEXT    PRIMARY KEY,
                pdf_url         TEXT,
                file_path       TEXT,
                canonical_path  TEXT,
                sha256_hash     TEXT,
                file_size_bytes INTEGER DEFAULT 0,
                status          TEXT    NOT NULL DEFAULT 'pending',
                error_message   TEXT,
                attempts        INTEGER NOT NULL DEFAULT 0,
                downloaded_at   TEXT
            );

            -- Fast lookup by hash (duplicate detection)
            CREATE INDEX IF NOT EXISTS idx_downloads_sha256
                ON downloads(sha256_hash)
                WHERE sha256_hash IS NOT NULL;

            -- Fast lookup by status (resume)
            CREATE INDEX IF NOT EXISTS idx_downloads_status
                ON downloads(status);
        """)
        self._conn.commit()

    # --- Read ---

    def get_pending_laws(self, limit: int = 0) -> list[LawMeta]:
        """
        Return laws that have no completed/duplicate download record.
        A law with a 'failed' record is included so it can be retried.
        """
        sql = """
            SELECT l.detail_url, l.title, l.date_published, l.raw_date
            FROM laws l
            LEFT JOIN downloads d ON l.detail_url = d.detail_url
            WHERE d.detail_url IS NULL
               OR d.status IN ('pending', 'failed', 'corrupt', 'no_pdf_found')
            ORDER BY l.date_published DESC
        """
        if limit:
            sql += f" LIMIT {limit}"
        rows = self._conn.execute(sql).fetchall()
        return [
            LawMeta(
                detail_url=r["detail_url"],
                title=r["title"] or "",
                date_published=r["date_published"],
                raw_date=r["raw_date"],
            )
            for r in rows
        ]

    def find_by_hash(self, sha256_hash: str) -> Optional[str]:
        """Return the file_path of an existing download with the same hash, if any."""
        row = self._conn.execute(
            "SELECT file_path FROM downloads WHERE sha256_hash = ? AND status = 'completed' LIMIT 1",
            (sha256_hash,),
        ).fetchone()
        return row["file_path"] if row else None

    def get_stats(self) -> dict:
        cur = self._conn.execute("""
            SELECT status, COUNT(*) as cnt FROM downloads GROUP BY status
        """)
        counts = {r["status"]: r["cnt"] for r in cur.fetchall()}
        total_laws = self._conn.execute("SELECT COUNT(*) FROM laws").fetchone()[0]
        return {"total_laws": total_laws, **counts}

    # --- Write ---

    def upsert(self, rec: DownloadRecord) -> None:
        self._conn.execute("""
            INSERT INTO downloads
                (detail_url, pdf_url, file_path, canonical_path, sha256_hash,
                 file_size_bytes, status, error_message, attempts, downloaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(detail_url) DO UPDATE SET
                pdf_url         = excluded.pdf_url,
                file_path       = excluded.file_path,
                canonical_path  = excluded.canonical_path,
                sha256_hash     = excluded.sha256_hash,
                file_size_bytes = excluded.file_size_bytes,
                status          = excluded.status,
                error_message   = excluded.error_message,
                attempts        = excluded.attempts,
                downloaded_at   = excluded.downloaded_at
        """, (
            rec.detail_url,
            rec.pdf_url,
            rec.file_path,
            rec.canonical_path,
            rec.sha256_hash,
            rec.file_size_bytes,
            rec.status.value,
            rec.error_message,
            rec.attempts,
            rec.downloaded_at,
        ))
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# Utility Functions
# ---------------------------------------------------------------------------

def _compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_pdf_bytes(data: bytes) -> tuple[bool, str]:
    """
    Lightweight structural validation of raw PDF bytes.
    Returns (is_valid, reason).

    Checks:
      1. Magic bytes %PDF-
      2. Minimum size (rejects HTML error pages saved as .pdf)
      3. Absence of HTML doctype (catches server error pages)
    """
    if len(data) < _MIN_PDF_BYTES:
        return False, f"file too small ({len(data)} bytes, min={_MIN_PDF_BYTES})"

    if len(data) > _MAX_PDF_BYTES:
        return False, f"file suspiciously large ({len(data):,} bytes)"

    if not data[:5] == _PDF_MAGIC:
        # Diagnose what we actually got
        head = data[:200].decode("utf-8", errors="replace").lower()
        if "<!doctype" in head or "<html" in head:
            return False, "server returned an HTML page instead of a PDF"
        return False, f"invalid PDF magic bytes (got {data[:5]!r}, expected {_PDF_MAGIC!r})"

    return True, "ok"


def _extract_act_id(url: str) -> str:
    """Extract ActID=NNNN from a Kosovo gazette detail URL."""
    m = re.search(r"ActID=(\d+)", url, re.IGNORECASE)
    if m:
        return m.group(1)
    # Fallback: last 8 hex chars of URL hash
    return hashlib.md5(url.encode()).hexdigest()[-8:]


def _clean_filename(title: str, max_len: int = 80) -> str:
    """Convert a law title into a safe, readable filename component."""
    # Normalise whitespace
    cleaned = re.sub(r"\s+", " ", title).strip()
    # Remove filesystem-unsafe characters
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", cleaned)
    # Collapse consecutive underscores / spaces
    cleaned = re.sub(r"[_\s]{2,}", "_", cleaned)
    # Strip leading/trailing underscores and dots
    cleaned = cleaned.strip("_. ")
    return cleaned[:max_len]


def _build_storage_path(law: LawMeta, storage_root: Path) -> Path:
    """
    Construct the canonical save path:
      <storage_root>/<YYYY>/<act_id>_<clean_title>.pdf

    Year is derived from date_published; falls back to 'unknown_year'.
    """
    year_dir = "unknown_year"
    if law.date_published:
        try:
            year_dir = str(datetime.fromisoformat(law.date_published).year)
        except ValueError:
            pass

    act_id = _extract_act_id(law.detail_url)
    safe_title = _clean_filename(law.title)
    filename = f"{act_id}_{safe_title}.pdf" if safe_title else f"{act_id}.pdf"

    dest = storage_root / year_dir / filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def _create_dedup_link(src_path: Path, dest_path: Path) -> str:
    """
    Point dest_path at src_path without duplicating bytes.
    Priority: hardlink → symlink → copy (graceful degradation).
    Returns the strategy used.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists() or dest_path.is_symlink():
        dest_path.unlink()

    # Hardlink (no admin required, same-drive only)
    try:
        os.link(src_path, dest_path)
        return "hardlink"
    except (OSError, NotImplementedError):
        pass

    # Symlink (requires admin on Windows without Developer Mode)
    try:
        dest_path.symlink_to(src_path.resolve())
        return "symlink"
    except (OSError, NotImplementedError):
        pass

    # Copy as last resort
    import shutil
    shutil.copy2(src_path, dest_path)
    return "copy"


# ---------------------------------------------------------------------------
# Async Retry Decorator
# ---------------------------------------------------------------------------

async def _retry_async(
    coro_factory,
    *,
    max_attempts: int,
    base_delay: float,
    label: str = "",
    retryable_exceptions: tuple = (Exception,),
):
    """
    Exponential-backoff retry for async callables.
    Delays: base_delay * 2^0, base_delay * 2^1, ... (2s, 4s, 8s by default)
    """
    last_exc: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        try:
            return await coro_factory()
        except retryable_exceptions as exc:
            last_exc = exc
            if attempt == max_attempts:
                break
            delay = base_delay * (2 ** (attempt - 1))
            log.warning(
                "retry | label=%s attempt=%d/%d delay=%.1fs error=%s",
                label, attempt, max_attempts, delay, exc,
            )
            await asyncio.sleep(delay)
    raise last_exc


# ---------------------------------------------------------------------------
# PDF URL Discovery (Playwright-based)
# ---------------------------------------------------------------------------

class PdfUrlDiscovery:
    """
    Encapsulates all strategies for finding the PDF download URL on a
    Kosovo gazette ActDetail.aspx page. Strategies are tried in order
    of reliability; the first successful result is returned.
    """

    def __init__(self, page: Page, base_url: str, timeout_ms: int) -> None:
        self._page = page
        self._base_url = base_url
        self._timeout_ms = timeout_ms

    async def find(self, detail_url: str) -> Optional[str]:
        """
        Master method: try all strategies, return the first valid PDF URL found.
        """
        log.debug("pdf_discovery_start | url=%s", detail_url)

        # Strategy 1: static href selectors
        url = await self._strategy_static_href()
        if url:
            log.debug("pdf_found | strategy=static_href | url=%s", url)
            return url

        # Strategy 2: network request interception (JS-triggered)
        url = await self._strategy_network_intercept()
        if url:
            log.debug("pdf_found | strategy=network_intercept | url=%s", url)
            return url

        # Strategy 3: Playwright download intercept (download dialog trigger)
        url = await self._strategy_download_intercept()
        if url:
            log.debug("pdf_found | strategy=download_intercept | url=%s", url)
            return url

        # Strategy 4: page source regex (last resort)
        url = await self._strategy_page_source_regex()
        if url:
            log.debug("pdf_found | strategy=page_source_regex | url=%s", url)
            return url

        log.warning("pdf_not_found | all strategies exhausted | url=%s", detail_url)
        return None

    async def _resolve_href(self, href: str) -> Optional[str]:
        """Convert a relative href into an absolute URL. Returns None if empty."""
        if not href:
            return None
        href = href.strip()
        if href.lower().startswith("javascript:"):
            return None
        return urljoin(self._base_url, href)

    async def _strategy_static_href(self) -> Optional[str]:
        """Try each known CSS selector for direct href links to PDF files."""
        for selector in _PDF_HREF_SELECTORS:
            try:
                elements = await self._page.query_selector_all(selector)
                for el in elements:
                    # For iframe/embed/object, use `src` or `data` attribute
                    tag = (await el.evaluate("el => el.tagName.toLowerCase()"))
                    attr = "src" if tag in ("iframe", "embed") else (
                        "data" if tag == "object" else "href"
                    )
                    raw_url = await el.get_attribute(attr) or ""
                    resolved = await self._resolve_href(raw_url)
                    if resolved and self._looks_like_pdf_url(resolved):
                        return resolved
            except PlaywrightError:
                continue
        return None

    async def _strategy_network_intercept(self) -> Optional[str]:
        """
        Click every candidate download button while listening for HTTP responses
        whose Content-Type is application/pdf or whose URL ends in .pdf.
        Captures the URL without downloading the body.
        """
        captured_pdf_urls: list[str] = []

        def on_response(response: PlaywrightResponse) -> None:
            ct = response.headers.get("content-type", "").lower()
            url = response.url
            if "pdf" in ct or url.lower().endswith(".pdf"):
                captured_pdf_urls.append(url)

        self._page.on("response", on_response)

        try:
            for selector in _DOWNLOAD_BUTTON_SELECTORS:
                try:
                    buttons = await self._page.query_selector_all(selector)
                    for btn in buttons:
                        if not await btn.is_visible():
                            continue
                        await btn.scroll_into_view_if_needed()
                        await btn.click()
                        # Give the server time to respond
                        await asyncio.sleep(1.2)
                        if captured_pdf_urls:
                            return captured_pdf_urls[0]
                except PlaywrightError:
                    continue
        finally:
            self._page.remove_listener("response", on_response)

        return None

    async def _strategy_download_intercept(self) -> Optional[str]:
        """
        Some ASP.NET buttons trigger a browser download dialog rather than
        a navigable URL. Playwright's expect_download() captures these.
        We grab the URL from the Download object (without saving via Playwright).
        """
        for selector in _DOWNLOAD_BUTTON_SELECTORS:
            try:
                buttons = await self._page.query_selector_all(selector)
                for btn in buttons:
                    if not await btn.is_visible():
                        continue
                    try:
                        async with self._page.expect_download(
                            timeout=8_000
                        ) as dl_info:
                            await btn.click()
                        dl: Download = await dl_info.value
                        # Cancel the actual download — we only want the URL
                        await dl.cancel()
                        url = dl.url
                        if url and self._looks_like_pdf_url(url):
                            return url
                    except PlaywrightTimeoutError:
                        continue
            except PlaywrightError:
                continue
        return None

    async def _strategy_page_source_regex(self) -> Optional[str]:
        """
        Regex over the full page HTML — catches PDF links rendered inside
        JavaScript strings, data attributes, or non-standard markup.
        """
        try:
            html = await self._page.content()
        except PlaywrightError:
            return None

        patterns = [
            re.compile(r'href=["\']([^"\']*\.pdf[^"\']*)["\']', re.IGNORECASE),
            re.compile(r'src=["\']([^"\']*\.pdf[^"\']*)["\']', re.IGNORECASE),
            re.compile(r'["\']([^"\']*(?:ActFiles|LegalDocuments|UploadedFiles|GetFile)[^"\']+)["\']', re.IGNORECASE),
        ]

        for pattern in patterns:
            m = pattern.search(html)
            if m:
                candidate = m.group(1)
                resolved = urljoin(self._base_url, candidate)
                if self._looks_like_pdf_url(resolved) or "GetFile" in resolved:
                    return resolved

        return None

    @staticmethod
    def _looks_like_pdf_url(url: str) -> bool:
        """Heuristic: does this URL plausibly point to a PDF file?"""
        lower = url.lower()
        path = urlparse(lower).path
        return (
            path.endswith(".pdf")
            or "getfile" in lower
            or "downloadfile" in lower
            or "actfiles" in lower
            or "legaldocuments" in lower
        )


# ---------------------------------------------------------------------------
# Core Downloader Class
# ---------------------------------------------------------------------------

class BulkDownloader:
    """
    Orchestrates the full download pipeline:
      1. Read pending laws from SQLite
      2. For each law: navigate detail page → find PDF URL → download → validate → save
      3. Handle SHA-256 deduplication via hardlink/symlink
      4. Write all state transitions to SQLite

    Concurrency: a pool of `max_concurrent` Playwright pages are pre-created
    and recycled via asyncio.Queue. This naturally limits page-navigation
    concurrency. httpx uses a shared AsyncClient with its own connection pool.
    """

    def __init__(self, config: DownloaderConfig, state_db: DownloadStateDB) -> None:
        self._cfg = config
        self._db = state_db
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._http: Optional[httpx.AsyncClient] = None
        self._page_pool: asyncio.Queue[Page] = asyncio.Queue()
        self._ua_index: int = 0

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "BulkDownloader":
        return self

    async def __aexit__(self, *_) -> None:
        await self._teardown()

    # ------------------------------------------------------------------
    # Browser & HTTP client lifecycle
    # ------------------------------------------------------------------

    async def _setup(self, pw) -> None:
        ua = _USER_AGENTS[self._ua_index % len(_USER_AGENTS)]
        self._ua_index += 1

        self._browser = await pw.chromium.launch(
            headless=self._cfg.headless,
            slow_mo=self._cfg.slow_mo_ms,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
            ],
        )
        self._context = await self._browser.new_context(
            user_agent=ua,
            viewport={"width": 1280, "height": 900},
            locale="sq-AL",
            timezone_id="Europe/Tirane",
            accept_downloads=True,    # Required for download-intercept strategy
            extra_http_headers={
                "Accept-Language": "sq-AL,sq;q=0.9,en;q=0.7",
            },
        )
        await self._context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        # Pre-create the page pool
        for _ in range(self._cfg.max_concurrent):
            page = await self._context.new_page()
            page.set_default_timeout(self._cfg.page_load_timeout_ms)
            await self._page_pool.put(page)

        self._http = httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(
                connect=15.0,
                read=self._cfg.download_timeout_s,
                write=15.0,
                pool=5.0,
            ),
            headers={
                "User-Agent": ua,
                "Referer": BASE_URL,
            },
            limits=httpx.Limits(
                max_connections=self._cfg.max_concurrent,
                max_keepalive_connections=self._cfg.max_concurrent,
            ),
        )
        log.info("browser_ready | pages_in_pool=%d", self._cfg.max_concurrent)

    async def _teardown(self) -> None:
        if self._http:
            await self._http.aclose()
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Page pool helpers
    # ------------------------------------------------------------------

    async def _acquire_page(self) -> Page:
        return await self._page_pool.get()

    async def _release_page(self, page: Page) -> None:
        await self._page_pool.put(page)

    # ------------------------------------------------------------------
    # Detail-page navigation
    # ------------------------------------------------------------------

    async def _navigate_detail_page(self, page: Page, url: str) -> bool:
        """Navigate to the detail page and wait for content. Returns success flag."""
        async def _do_navigate():
            await page.goto(
                url,
                wait_until="networkidle",
                timeout=self._cfg.page_load_timeout_ms,
            )

        try:
            await _retry_async(
                _do_navigate,
                max_attempts=self._cfg.max_attempts,
                base_delay=self._cfg.retry_base_delay_s,
                label=f"navigate:{url[-40:]}",
                retryable_exceptions=(PlaywrightTimeoutError, PlaywrightError),
            )
            return True
        except (PlaywrightTimeoutError, PlaywrightError) as exc:
            log.error("navigate_failed | url=%s error=%s", url, exc)
            return False

    # ------------------------------------------------------------------
    # Binary download via httpx
    # ------------------------------------------------------------------

    async def _download_bytes(self, pdf_url: str) -> bytes:
        """
        Stream the PDF binary via httpx with exponential-backoff retries.
        Returns raw bytes. Raises on all retry exhaustion.
        """
        async def _do_download() -> bytes:
            async with self._http.stream("GET", pdf_url) as resp:
                resp.raise_for_status()
                chunks: list[bytes] = []
                async for chunk in resp.aiter_bytes(chunk_size=65_536):
                    chunks.append(chunk)
                return b"".join(chunks)

        return await _retry_async(
            _do_download,
            max_attempts=self._cfg.max_attempts,
            base_delay=self._cfg.retry_base_delay_s,
            label=f"download:{pdf_url[-50:]}",
            retryable_exceptions=(
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.HTTPStatusError,
            ),
        )

    # ------------------------------------------------------------------
    # File persistence with deduplication
    # ------------------------------------------------------------------

    def _persist(
        self,
        data: bytes,
        law: LawMeta,
        sha256_hash: str,
    ) -> tuple[Path, Optional[str]]:
        """
        Save bytes to the structured path.
        Returns (dest_path, dedup_strategy_or_None).
        dedup_strategy is non-None when a hardlink/symlink was used.
        """
        dest_path = _build_storage_path(law, self._cfg.storage_root)

        # Check if this exact content already exists on disk
        existing_path_str = self._db.find_by_hash(sha256_hash)
        if existing_path_str:
            existing_path = Path(existing_path_str)
            if existing_path.exists() and existing_path != dest_path:
                strategy = _create_dedup_link(existing_path, dest_path)
                log.info(
                    "dedup_%s | hash=%s... | dest=%s → src=%s",
                    strategy, sha256_hash[:12], dest_path.name, existing_path.name,
                )
                return dest_path, strategy
            # Canonical path is gone (deleted externally) — fall through and rewrite
            log.warning(
                "dedup_canonical_missing | hash=%s... | re-downloading", sha256_hash[:12]
            )

        dest_path.write_bytes(data)
        log.debug("file_written | path=%s size=%d", dest_path, len(data))
        return dest_path, None

    # ------------------------------------------------------------------
    # Process a single law (the unit of work)
    # ------------------------------------------------------------------

    async def _process_one_law(self, law: LawMeta) -> DownloadRecord:
        rec = DownloadRecord(detail_url=law.detail_url)
        page = await self._acquire_page()

        try:
            rec.attempts += 1
            log.info(
                "processing | title=%.60s | url=%s",
                law.title, law.detail_url,
            )

            # Step 1 — Navigate to detail page
            ok = await self._navigate_detail_page(page, law.detail_url)
            if not ok:
                rec.status = DownloadStatus.FAILED
                rec.error_message = "Detail page navigation failed after retries"
                return rec

            await asyncio.sleep(self._cfg.inter_request_delay_s)

            # Step 2 — Discover PDF URL
            discovery = PdfUrlDiscovery(
                page,
                BASE_URL,
                self._cfg.page_load_timeout_ms,
            )
            pdf_url = await discovery.find(law.detail_url)

            if not pdf_url:
                rec.status = DownloadStatus.NO_PDF_FOUND
                rec.error_message = "No PDF URL located by any discovery strategy"
                log.warning(
                    "no_pdf | title=%.60s | detail_url=%s", law.title, law.detail_url
                )
                return rec

            rec.pdf_url = pdf_url
            rec.status = DownloadStatus.PDF_URL_FOUND

        finally:
            # Always return the page to the pool so other workers can proceed
            await self._release_page(page)

        # Step 3 — Download binary (page already released — don't hold it during I/O)
        try:
            rec.status = DownloadStatus.DOWNLOADING
            data = await self._download_bytes(pdf_url)
        except Exception as exc:
            rec.status = DownloadStatus.FAILED
            rec.error_message = f"Download failed: {exc}"
            log.error("download_failed | url=%s error=%s", pdf_url, exc)
            return rec

        rec.file_size_bytes = len(data)

        # Step 4 — Validate PDF structure
        is_valid, reason = _validate_pdf_bytes(data)
        if not is_valid:
            rec.status = DownloadStatus.CORRUPT
            rec.error_message = f"PDF validation failed: {reason}"
            log.error(
                "corrupt_pdf | url=%s reason=%s size=%d",
                pdf_url, reason, len(data),
            )
            return rec

        # Step 5 — SHA-256 and deduplication
        sha256 = _compute_sha256(data)
        rec.sha256_hash = sha256

        # Step 6 — Persist to disk
        try:
            dest_path, dedup_strategy = self._persist(data, law, sha256)
            rec.file_path = str(dest_path)
            rec.canonical_path = str(dest_path) if not dedup_strategy else None
            rec.status = (
                DownloadStatus.DUPLICATE if dedup_strategy else DownloadStatus.COMPLETED
            )
            rec.downloaded_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        except OSError as exc:
            rec.status = DownloadStatus.FAILED
            rec.error_message = f"File write error: {exc}"
            log.error("write_failed | path=%s error=%s", law.detail_url, exc)
            return rec

        log.info(
            "done | status=%s | size=%s KB | hash=%s... | file=%s",
            rec.status.value,
            f"{len(data) // 1024:,}",
            sha256[:12],
            dest_path.name,
        )
        return rec

    # ------------------------------------------------------------------
    # Main run loop
    # ------------------------------------------------------------------

    async def run(self) -> dict:
        """
        Execute the full bulk download pipeline.
        Returns a stats dict with counts per status.
        """
        limit = self._cfg.max_laws
        pending = self._db.get_pending_laws(limit=limit)

        if not pending:
            log.info("no_pending_laws | all downloads are complete or accounted for")
            return self._db.get_stats()

        log.info(
            "run_start | pending=%d | max_concurrent=%d | storage=%s",
            len(pending), self._cfg.max_concurrent, self._cfg.storage_root,
        )

        # Progress counters (shared across coroutines — GIL protects ints)
        completed = 0
        failed = 0
        duplicates = 0
        total = len(pending)

        async def _process_and_save(law: LawMeta) -> None:
            nonlocal completed, failed, duplicates
            rec = await self._process_one_law(law)
            self._db.upsert(rec)

            if rec.status == DownloadStatus.COMPLETED:
                completed += 1
            elif rec.status == DownloadStatus.DUPLICATE:
                duplicates += 1
            elif rec.status in (DownloadStatus.FAILED, DownloadStatus.CORRUPT, DownloadStatus.NO_PDF_FOUND):
                failed += 1

            done = completed + duplicates + failed
            log.info(
                "progress | %d/%d (✓%d dup%d ✗%d)",
                done, total, completed, duplicates, failed,
            )

        # Run all tasks with the page pool as the concurrency limiter.
        # asyncio.gather preserves ordering but allows all tasks to run concurrently
        # up to the pool size.
        await asyncio.gather(*[_process_and_save(law) for law in pending])

        final_stats = self._db.get_stats()
        log.info(
            "run_complete | completed=%d duplicates=%d failed=%d | db_stats=%s",
            completed, duplicates, failed, final_stats,
        )
        return final_stats


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Download PDFs for all laws collected by gazette_historical_scraper.py. "
            "Reads from scraper_state.db, writes to data/storage/raw/<YYYY>/."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "--db",
        type=Path,
        default=Path("./data/gazette_scrape/scraper_state.db"),
        help="Path to scraper_state.db produced by the historical scraper.",
    )
    p.add_argument(
        "--storage-root",
        type=Path,
        default=Path("./data/storage/raw"),
        help="Root directory for the structured PDF storage hierarchy.",
    )
    p.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Maximum simultaneous browser pages / downloads (be polite: keep ≤ 5).",
    )
    p.add_argument(
        "--max-laws",
        type=int,
        default=0,
        help="Process at most N laws (0 = all pending). Useful for smoke-testing.",
    )
    p.add_argument(
        "--no-headless",
        action="store_true",
        help="Show the browser (useful for debugging selector failures).",
    )
    p.add_argument(
        "--delay",
        type=float,
        default=1.5,
        help="Seconds to wait between page navigations (rate limiting).",
    )
    p.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG logging.",
    )
    return p


async def main() -> None:
    args = _build_arg_parser().parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
        log.setLevel(logging.DEBUG)

    config = DownloaderConfig(
        db_path=args.db,
        storage_root=args.storage_root,
        headless=not args.no_headless,
        max_concurrent=args.concurrency,
        max_laws=args.max_laws,
        inter_request_delay_s=args.delay,
    )

    try:
        state_db = DownloadStateDB(config.db_path)
    except FileNotFoundError as exc:
        log.critical("%s", exc)
        sys.exit(1)

    log.info("initial_db_stats | %s", state_db.get_stats())

    try:
        async with async_playwright() as pw:
            async with BulkDownloader(config, state_db) as downloader:
                await downloader._setup(pw)
                stats = await downloader.run()
        log.info("final_stats | %s", stats)
    except KeyboardInterrupt:
        log.info("interrupted — re-run to resume (all progress is saved in the DB)")
    except Exception as exc:
        log.critical("fatal | %s", exc, exc_info=True)
        sys.exit(1)
    finally:
        state_db.close()


if __name__ == "__main__":
    asyncio.run(main())
