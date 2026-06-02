#!/usr/bin/env python3
"""
Kosovo Official Gazette — Complete Historical Law Scraper
Target: https://gzk.rks-gov.net/LawInForceList.aspx

WHY PLAYWRIGHT:
  The target is ASP.NET WebForms. Pagination fires __doPostBack() which
  submits a hidden form carrying __VIEWSTATE + __EVENTVALIDATION tokens.
  Any HTTP client that doesn't execute that JavaScript will silently
  re-fetch page 1 on every "page 2" request. Playwright drives a real
  Chromium instance, so postbacks work identically to a human browser.

CHECKPOINTING:
  SQLite is the source-of-truth for scraper state.
  JSONL is the append-only output stream for downstream consumers.
  Re-running the script is safe — already-processed pages are skipped.

LAST-PAGE DETECTION:
  Primary  : The "Next" / ">" control is absent or is a <span> not <a>.
  Fallback : The SHA-256 fingerprint of the extracted row data matches
             the previous page's fingerprint (content loop detection).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    ElementHandle,
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

# ---------------------------------------------------------------------------
# Logging — structured, levelled, timestamped
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)-8s] %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("gazette_scraper")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BASE_URL = "https://gzk.rks-gov.net/"
TARGET_URL = "https://gzk.rks-gov.net/LawInForceList.aspx"

# Ordered waterfall of CSS selectors to locate the main law table.
# Kosovo Gazette has been observed using both Telerik RadGrid and ASP.NET GridView.
_TABLE_SELECTORS: list[str] = [
    "table.rgMasterTable",                          # Telerik RadGrid (most common on .gov.net sites)
    "div.rgMasterTable table",
    "table[id*='GridView']",                        # ASP.NET standard GridView
    "table[id*='gvLaws']",
    "table[id*='gvList']",
    "table[id*='Grid']",
    "#ctl00_ContentPlaceHolder1_GridView1",
    "#ctl00_ContentPlaceHolder1_gvLaws",
    "#ctl00_cphMain_GridView1",
    "div.t-grid-content table",                     # older Telerik
    "table.ms-listviewtable",                       # SharePoint-style fallback
]

# Selectors for "Next page" anchor elements (priority order).
# Telerik uses rgPageNext; ASP.NET GridView uses a plain <a> containing ">".
_NEXT_PAGE_SELECTORS: list[str] = [
    "a.rgPageNext",                      # Telerik "next page" class
    "input.rgPageNext",
    "td.rgPagerCell a[title*='Next']",
    "td.rgPagerCell a[title*='next']",
    "div.rgNumPart ~ a",
    # ASP.NET GridView pager — the link whose text is literally ">" or ">>"
    "tr > td[colspan] > table a",
    "tr.gridPager a",
]

# User-agent pool — rotate per session to reduce fingerprinting
_USER_AGENTS: list[str] = [
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/123.0.6312.58 Safari/537.36 Edg/123.0.2420.53"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.3 Safari/605.1.15"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) "
        "Gecko/20100101 Firefox/124.0"
    ),
]

_UA_INDEX: int = 0   # Incremented per browser context creation


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass
class ScraperConfig:
    target_url: str = TARGET_URL
    base_url: str = BASE_URL

    # Browser
    headless: bool = True           # Set False to watch the browser for debugging
    slow_mo_ms: int = 0             # Add delay (ms) between Playwright actions for debug
    viewport_width: int = 1440
    viewport_height: int = 900

    # Timing
    page_load_timeout_ms: int = 45_000
    table_update_timeout_ms: int = 30_000
    inter_page_delay_ms: int = 1_800    # Polite delay between page transitions
    retry_delay_ms: int = 5_000

    # Resilience
    max_retries_per_page: int = 3
    max_consecutive_identical_pages: int = 2   # Loop detection threshold

    # Limits (0 = no limit)
    max_pages: int = 0

    # Output
    output_dir: Path = field(default_factory=lambda: Path("./data/gazette_scrape"))
    jsonl_filename: str = "laws.jsonl"
    db_filename: str = "scraper_state.db"


# ---------------------------------------------------------------------------
# Data Model
# ---------------------------------------------------------------------------

@dataclass
class LawRecord:
    title: str
    date_published: Optional[str]    # ISO format YYYY-MM-DD, or None if unparseable
    detail_url: str                  # Absolute URL to ActDetail.aspx
    raw_date: str                    # Original date string from the page
    page_number: int
    scraped_at: str = field(
        default_factory=lambda: datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    )


# ---------------------------------------------------------------------------
# State Database (SQLite)
# ---------------------------------------------------------------------------

class StateDB:
    """
    SQLite-backed scraper state.

    Tables:
      pages  — one row per scraped page (idempotency key)
      laws   — one row per unique law URL  (deduplication key)
    """

    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        self._conn: sqlite3.Connection = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._bootstrap()

    def _bootstrap(self) -> None:
        cur = self._conn.cursor()
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS pages (
                page_number  INTEGER PRIMARY KEY,
                row_count    INTEGER NOT NULL,
                page_hash    TEXT    NOT NULL,
                processed_at TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS laws (
                detail_url      TEXT PRIMARY KEY,
                title           TEXT NOT NULL,
                date_published  TEXT,
                raw_date        TEXT,
                page_number     INTEGER,
                scraped_at      TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_laws_date ON laws(date_published);
        """)
        self._conn.commit()

    # --- Pages ---

    def is_page_processed(self, page_number: int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM pages WHERE page_number = ?", (page_number,)
        ).fetchone()
        return row is not None

    def mark_page_processed(
        self, page_number: int, row_count: int, page_hash: str
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO pages (page_number, row_count, page_hash, processed_at)
            VALUES (?, ?, ?, ?)
            """,
            (page_number, row_count, page_hash, datetime.utcnow().isoformat()),
        )
        self._conn.commit()

    def get_last_processed_page(self) -> int:
        """Returns the highest consecutive processed page number, 0 if none."""
        rows = self._conn.execute(
            "SELECT page_number FROM pages ORDER BY page_number ASC"
        ).fetchall()
        if not rows:
            return 0
        pages = {r["page_number"] for r in rows}
        last_consecutive = 0
        for n in range(1, max(pages) + 2):
            if n in pages:
                last_consecutive = n
            else:
                break
        return last_consecutive

    def get_page_hash(self, page_number: int) -> Optional[str]:
        row = self._conn.execute(
            "SELECT page_hash FROM pages WHERE page_number = ?", (page_number,)
        ).fetchone()
        return row["page_hash"] if row else None

    # --- Laws ---

    def is_url_scraped(self, url: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM laws WHERE detail_url = ?", (url,)
        ).fetchone()
        return row is not None

    def save_law(self, record: LawRecord) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO laws
                (detail_url, title, date_published, raw_date, page_number, scraped_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                record.detail_url,
                record.title,
                record.date_published,
                record.raw_date,
                record.page_number,
                record.scraped_at,
            ),
        )
        self._conn.commit()

    def get_stats(self) -> dict:
        total_laws = self._conn.execute("SELECT COUNT(*) FROM laws").fetchone()[0]
        total_pages = self._conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
        last_page = self.get_last_processed_page()
        return {
            "total_laws": total_laws,
            "total_pages_processed": total_pages,
            "last_consecutive_page": last_page,
        }

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# Date Parsing
# ---------------------------------------------------------------------------

# Patterns are ordered by specificity / frequency on Kosovo government sites
_DATE_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(\d{4})-(\d{2})-(\d{2})"), "%Y-%m-%d"),          # ISO already
    (re.compile(r"(\d{2})\.(\d{2})\.(\d{4})"), "%d.%m.%Y"),        # 27.05.2026
    (re.compile(r"(\d{2})/(\d{2})/(\d{4})"), "%d/%m/%Y"),          # 27/05/2026
    (re.compile(r"(\d{2})-(\d{2})-(\d{4})"), "%d-%m-%Y"),          # 27-05-2026
    (re.compile(r"(\d{1,2})\s+(\w+)\s+(\d{4})"), None),            # 27 May 2026
]

_MONTH_NAMES: dict[str, int] = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    # Albanian month names
    "janar": 1, "shkurt": 2, "mars": 3, "prill": 4,
    "maj": 5, "qershor": 6, "korrik": 7, "gusht": 8,
    "shtator": 9, "tetor": 10, "nëntor": 11, "dhjetor": 12,
    # Serbian month names
    "januar": 1, "februar": 2, "mart": 3, "april": 4,
    "jun": 6, "jul": 7, "avgust": 8,
    "septembar": 9, "oktobar": 10, "novembar": 11, "decembar": 12,
}


def _parse_date(raw: str) -> Optional[str]:
    """
    Attempt to parse any date string found in the gazette into ISO YYYY-MM-DD.
    Returns None if all patterns fail.
    """
    if not raw:
        return None

    cleaned = raw.strip()

    # Try strptime-compatible patterns
    for pattern, fmt in _DATE_PATTERNS:
        if fmt is None:
            # Named month pattern
            m = pattern.search(cleaned)
            if m:
                day, month_str, year = m.group(1), m.group(2).lower(), m.group(3)
                month = _MONTH_NAMES.get(month_str)
                if month:
                    try:
                        return datetime(int(year), month, int(day)).strftime("%Y-%m-%d")
                    except ValueError:
                        continue
        else:
            m = pattern.search(cleaned)
            if m:
                try:
                    matched_str = m.group(0)
                    return datetime.strptime(matched_str, fmt).strftime("%Y-%m-%d")
                except ValueError:
                    continue

    log.warning("date_parse_failed | raw=%r", raw)
    return None


# ---------------------------------------------------------------------------
# Core Scraper Class
# ---------------------------------------------------------------------------

class KosovoGazetteScraper:
    """
    Full-historical scraper for gzk.rks-gov.net/LawInForceList.aspx.

    Usage:
        config = ScraperConfig(headless=True)
        state  = StateDB(config.output_dir / config.db_filename)
        async with KosovoGazetteScraper(config, state) as scraper:
            total = await scraper.run()
    """

    def __init__(self, config: ScraperConfig, state: StateDB) -> None:
        self._cfg = config
        self._db = state
        self._jsonl_path = config.output_dir / config.jsonl_filename
        self._jsonl_file = None          # opened in __aenter__
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._ua_index: int = 0

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "KosovoGazetteScraper":
        self._cfg.output_dir.mkdir(parents=True, exist_ok=True)
        self._jsonl_file = open(self._jsonl_path, "a", encoding="utf-8")
        log.info("jsonl_output | path=%s", self._jsonl_path)
        return self

    async def __aexit__(self, *_) -> None:
        if self._jsonl_file:
            self._jsonl_file.close()
        await self._close_browser()

    # ------------------------------------------------------------------
    # Browser lifecycle
    # ------------------------------------------------------------------

    async def _open_browser(self, pw) -> None:
        ua = _USER_AGENTS[self._ua_index % len(_USER_AGENTS)]
        self._ua_index += 1

        self._browser = await pw.chromium.launch(
            headless=self._cfg.headless,
            slow_mo=self._cfg.slow_mo_ms,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
                "--disable-setuid-sandbox",
            ],
        )
        self._context = await self._browser.new_context(
            user_agent=ua,
            viewport={
                "width": self._cfg.viewport_width,
                "height": self._cfg.viewport_height,
            },
            locale="sq-AL",
            timezone_id="Europe/Tirane",
            extra_http_headers={
                "Accept-Language": "sq-AL,sq;q=0.9,en-US;q=0.8,en;q=0.7",
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;"
                    "q=0.9,image/avif,image/webp,*/*;q=0.8"
                ),
            },
        )

        # Mask WebDriver flag to bypass basic bot detection
        await self._context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        self._page = await self._context.new_page()
        self._page.set_default_timeout(self._cfg.page_load_timeout_ms)
        log.info("browser_opened | headless=%s | ua=%s…", self._cfg.headless, ua[:40])

    async def _close_browser(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Table detection
    # ------------------------------------------------------------------

    async def _find_law_table(self) -> Optional[ElementHandle]:
        """
        Try each known selector in priority order.
        Logs the first selector that succeeds so you can hardcode it later.
        """
        for selector in _TABLE_SELECTORS:
            try:
                el = await self._page.query_selector(selector)
                if el:
                    log.info("table_found | selector=%r", selector)
                    return el
            except PlaywrightError:
                continue

        # Last-resort: find the widest table on the page (heuristic)
        tables = await self._page.query_selector_all("table")
        best: Optional[ElementHandle] = None
        best_rows = 0
        for table in tables:
            rows = await table.query_selector_all("tr")
            if len(rows) > best_rows:
                best_rows = len(rows)
                best = table

        if best and best_rows >= 3:
            log.warning(
                "table_found_by_heuristic | rows=%d (no known selector matched)", best_rows
            )
            return best

        log.critical("table_not_found — page source may have changed")
        return None

    # ------------------------------------------------------------------
    # Row extraction
    # ------------------------------------------------------------------

    async def _extract_rows(
        self, table: ElementHandle, page_number: int
    ) -> list[LawRecord]:
        """
        Parse every data row in the table into a LawRecord.
        Skips header rows and the pagination footer row.
        A try-except per row means one bad row never aborts the page.
        """
        rows = await table.query_selector_all("tr")
        records: list[LawRecord] = []

        for row_idx, row in enumerate(rows):
            try:
                row_class = (await row.get_attribute("class") or "").lower()

                # Skip header rows (GridHeader, rgHeader, etc.)
                if any(kw in row_class for kw in ("header", "rgpager", "pager", "footer")):
                    continue

                cells = await row.query_selector_all("td")
                if len(cells) < 2:
                    continue

                # --- Title cell (first td, may contain an <a> tag) ---
                title_cell = cells[0]
                title_link = await title_cell.query_selector("a")

                if title_link:
                    title_raw = await title_link.inner_text()
                    href = await title_link.get_attribute("href") or ""
                else:
                    title_raw = await title_cell.inner_text()
                    href = ""

                title = re.sub(r"\s+", " ", title_raw).strip()
                if not title:
                    continue

                # Build absolute detail URL
                if href:
                    detail_url = urljoin(self._cfg.base_url, href.strip())
                else:
                    # No link — synthesize a URL from title hash so the record is still useful
                    title_slug = hashlib.md5(title.encode()).hexdigest()[:10]
                    detail_url = f"{self._cfg.base_url}ActDetail.aspx?fallback={title_slug}"
                    log.debug("no_detail_link | row=%d title=%r", row_idx, title[:60])

                # --- Date cell (second td) ---
                date_cell = cells[1]
                raw_date = re.sub(r"\s+", " ", await date_cell.inner_text()).strip()
                iso_date = _parse_date(raw_date)

                record = LawRecord(
                    title=title,
                    date_published=iso_date,
                    detail_url=detail_url,
                    raw_date=raw_date,
                    page_number=page_number,
                )
                records.append(record)

            except PlaywrightError as exc:
                log.warning("row_extraction_playwright_error | row=%d error=%s", row_idx, exc)
                continue
            except Exception as exc:
                log.warning("row_extraction_error | row=%d error=%s", row_idx, exc)
                continue

        log.debug("rows_extracted | page=%d count=%d", page_number, len(records))
        return records

    # ------------------------------------------------------------------
    # Page fingerprinting (loop / last-page detection)
    # ------------------------------------------------------------------

    @staticmethod
    def _fingerprint(records: list[LawRecord]) -> str:
        """SHA-256 of sorted detail URLs — stable across minor rendering differences."""
        key = "|".join(sorted(r.detail_url for r in records))
        return hashlib.sha256(key.encode()).hexdigest()

    # ------------------------------------------------------------------
    # Pagination detection
    # ------------------------------------------------------------------

    async def _find_next_page_element(self) -> Optional[ElementHandle]:
        """
        Locate the 'Next page' element.

        Strategy A — named selectors for Telerik / GridView.
        Strategy B — scan all <a> tags in known pager containers for
                     text that looks like a next-page trigger (">", ">>",
                     "Next", "Vijues", "Следећа").
        Strategy C — scan __doPostBack hrefs for ascending page numbers.

        Returns the ElementHandle to click, or None if no next page.
        """
        # Strategy A: known selectors
        for sel in _NEXT_PAGE_SELECTORS:
            try:
                elements = await self._page.query_selector_all(sel)
                for el in elements:
                    text = (await el.inner_text()).strip()
                    if text in (">", ">>", "Next", "Vijues", "Следећа", "Weiter", "›", "»"):
                        if await el.is_visible() and await el.is_enabled():
                            log.debug("next_page_found | selector=%r text=%r", sel, text)
                            return el
            except PlaywrightError:
                continue

        # Strategy B: generic text scan over all <a> tags
        all_links = await self._page.query_selector_all("a")
        for link in all_links:
            try:
                text = (await link.inner_text()).strip()
                if text in (">", ">>", "›", "»", "Next", "Vijues"):
                    if await link.is_visible():
                        log.debug("next_page_found | strategy=text_scan text=%r", text)
                        return link
            except PlaywrightError:
                continue

        # Strategy C: find page-number links and pick the one after the active/bold one
        next_link = await self._find_next_numeric_page_link()
        if next_link:
            return next_link

        return None

    async def _find_next_numeric_page_link(self) -> Optional[ElementHandle]:
        """
        Find numeric pagination links, identify current page (bold/span/no-link),
        and return the anchor for current+1.
        """
        # Gather all links that call __doPostBack with a Page$ argument
        all_links = await self._page.query_selector_all("a[href*='__doPostBack']")
        page_links: list[tuple[int, ElementHandle]] = []

        for link in all_links:
            try:
                href = await link.get_attribute("href") or ""
                m = re.search(r"Page\$(\d+)", href, re.IGNORECASE)
                if m:
                    page_links.append((int(m.group(1)), link))
            except PlaywrightError:
                continue

        if not page_links:
            return None

        page_links.sort(key=lambda x: x[0])
        log.debug(
            "numeric_page_links | found=%d range=%s",
            len(page_links),
            f"{page_links[0][0]}–{page_links[-1][0]}",
        )

        # Find the current page number — look for <b>, <span>, or disabled element
        current_page_num: Optional[int] = None
        for sel in ["b", "span[class*='current']", "span[class*='selected']"]:
            el = await self._page.query_selector(sel)
            if el:
                text = (await el.inner_text()).strip()
                if text.isdigit():
                    current_page_num = int(text)
                    break

        if current_page_num is not None:
            for num, link in page_links:
                if num == current_page_num + 1:
                    return link

        # Fallback: if we can't identify current, return the highest-numbered link
        if page_links:
            return page_links[-1][1]

        return None

    # ------------------------------------------------------------------
    # Navigation with explicit content-change wait
    # ------------------------------------------------------------------

    async def _wait_for_content_change(self, old_fingerprint: str) -> bool:
        """
        After clicking a pagination control, wait until the table content
        changes (fingerprint differs from old_fingerprint).
        Returns True if content changed, False on timeout.

        Rationale: ASP.NET postbacks sometimes complete before Playwright's
        'networkidle' fires, and sometimes 'networkidle' fires before the
        DOM is updated. A content-hash comparison is the most reliable signal.
        """
        deadline = asyncio.get_event_loop().time() + (
            self._cfg.table_update_timeout_ms / 1000.0
        )

        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.4)
            table = await self._find_law_table()
            if not table:
                continue
            rows = await self._extract_rows(table, page_number=-1)
            if rows and self._fingerprint(rows) != old_fingerprint:
                return True

        log.warning("content_change_timeout | waited=%ds", self._cfg.table_update_timeout_ms // 1000)
        return False

    async def _navigate_to_next_page(self, current_fingerprint: str) -> bool:
        """
        Click 'next page', wait for content update.
        Retries up to max_retries_per_page on failure.
        Returns True if successfully navigated to a new page.
        """
        for attempt in range(1, self._cfg.max_retries_per_page + 1):
            next_el = await self._find_next_page_element()
            if next_el is None:
                log.info("pagination_exhausted | no next-page element found")
                return False

            try:
                # Scroll into view and click (ASP.NET pagers are often below the fold)
                await next_el.scroll_into_view_if_needed()
                await asyncio.sleep(0.2)
                await next_el.click()

                # Wait for network to settle first...
                try:
                    await self._page.wait_for_load_state(
                        "networkidle",
                        timeout=self._cfg.table_update_timeout_ms,
                    )
                except PlaywrightTimeoutError:
                    log.warning(
                        "networkidle_timeout | attempt=%d (continuing with content check)",
                        attempt,
                    )

                # ...then confirm the DOM actually updated
                changed = await self._wait_for_content_change(current_fingerprint)
                if changed:
                    await asyncio.sleep(self._cfg.inter_page_delay_ms / 1000.0)
                    return True

                log.warning(
                    "page_content_unchanged | attempt=%d (possible last page or click miss)",
                    attempt,
                )
                if attempt < self._cfg.max_retries_per_page:
                    await asyncio.sleep(self._cfg.retry_delay_ms / 1000.0)

            except PlaywrightTimeoutError as exc:
                log.warning("navigation_timeout | attempt=%d error=%s", attempt, exc)
                if attempt < self._cfg.max_retries_per_page:
                    await asyncio.sleep(self._cfg.retry_delay_ms / 1000.0)
            except PlaywrightError as exc:
                log.error("navigation_playwright_error | attempt=%d error=%s", attempt, exc)
                break

        return False

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def _write_jsonl(self, records: list[LawRecord]) -> None:
        """Append records to the JSONL file immediately after page extraction."""
        for r in records:
            line = json.dumps(asdict(r), ensure_ascii=False)
            self._jsonl_file.write(line + "\n")
        self._jsonl_file.flush()

    # ------------------------------------------------------------------
    # Main run loop
    # ------------------------------------------------------------------

    async def run(self) -> int:
        """
        Execute the full scrape.
        Returns total number of new law records written.
        """
        stats = self._db.get_stats()
        resume_from = stats["last_consecutive_page"] + 1
        log.info(
            "scrape_start | resume_from_page=%d | already_in_db=%d",
            resume_from,
            stats["total_laws"],
        )

        total_new = 0
        consecutive_identical = 0
        last_fingerprint: Optional[str] = None

        async with async_playwright() as pw:
            await self._open_browser(pw)

            # --- Load the target page ---
            log.info("loading_target_url | url=%s", self._cfg.target_url)
            await self._page.goto(
                self._cfg.target_url,
                wait_until="networkidle",
                timeout=self._cfg.page_load_timeout_ms,
            )

            # --- Navigate to the resume page (if resuming mid-run) ---
            if resume_from > 1:
                log.info("fast_forwarding | target_page=%d", resume_from)
                navigated = await self._fast_forward_to_page(resume_from)
                if not navigated:
                    log.error("fast_forward_failed — starting from page 1")
                    resume_from = 1

            # --- Main pagination loop ---
            page_number = resume_from
            while True:
                if self._cfg.max_pages and page_number > self._cfg.max_pages:
                    log.info("max_pages_reached | limit=%d", self._cfg.max_pages)
                    break

                log.info("processing_page | page=%d", page_number)

                # Skip already-processed pages (resumability)
                if self._db.is_page_processed(page_number):
                    log.info("page_already_processed | page=%d — skipping", page_number)
                    if not await self._navigate_to_next_page(last_fingerprint or ""):
                        break
                    page_number += 1
                    continue

                # Extract data
                table = await self._find_law_table()
                if not table:
                    log.critical("table_not_found | page=%d — aborting", page_number)
                    break

                records = await self._extract_rows(table, page_number)
                if not records:
                    log.warning("no_rows_extracted | page=%d", page_number)
                    # Could be last page with empty content — treat as done
                    break

                current_fingerprint = self._fingerprint(records)

                # Loop detection
                if current_fingerprint == last_fingerprint:
                    consecutive_identical += 1
                    log.warning(
                        "identical_page_detected | page=%d consecutive=%d",
                        page_number,
                        consecutive_identical,
                    )
                    if consecutive_identical >= self._cfg.max_consecutive_identical_pages:
                        log.info(
                            "loop_detected | stopping after %d identical pages",
                            consecutive_identical,
                        )
                        break
                else:
                    consecutive_identical = 0

                last_fingerprint = current_fingerprint

                # Deduplicate and save
                new_this_page = 0
                for record in records:
                    if not self._db.is_url_scraped(record.detail_url):
                        self._db.save_law(record)
                        new_this_page += 1
                    else:
                        log.debug("url_already_scraped | url=%s", record.detail_url)

                self._write_jsonl(records)
                self._db.mark_page_processed(
                    page_number, len(records), current_fingerprint
                )

                total_new += new_this_page
                log.info(
                    "page_done | page=%d rows=%d new=%d total_new=%d",
                    page_number,
                    len(records),
                    new_this_page,
                    total_new,
                )

                # Navigate to next page
                navigated = await self._navigate_to_next_page(current_fingerprint)
                if not navigated:
                    log.info("scrape_complete | last_page=%d", page_number)
                    break

                page_number += 1

        final_stats = self._db.get_stats()
        log.info(
            "scrape_finished | new_records=%d total_in_db=%d pages_processed=%d",
            total_new,
            final_stats["total_laws"],
            final_stats["total_pages_processed"],
        )
        return total_new

    # ------------------------------------------------------------------
    # Fast-forward helper (for resuming mid-run)
    # ------------------------------------------------------------------

    async def _fast_forward_to_page(self, target_page: int) -> bool:
        """
        Navigate through pagination silently until reaching `target_page`.
        Uses __doPostBack directly via page.evaluate() for speed when
        the pager only shows a limited window of page numbers.
        """
        log.info("fast_forwarding | navigating_to_page=%d", target_page)

        for page_num in range(2, target_page + 1):
            # Try direct JS postback (fastest path — bypasses UI clicks)
            try:
                result = await self._page.evaluate(
                    f"() => {{ __doPostBack('ctl00$ContentPlaceHolder1$GridView1', 'Page${page_num}'); return true; }}"
                )
                if result:
                    await self._page.wait_for_load_state(
                        "networkidle", timeout=self._cfg.table_update_timeout_ms
                    )
                    continue
            except Exception:
                pass

            # Fallback: click the page number link
            table = await self._find_law_table()
            if not table:
                return False

            rows = await self._extract_rows(table, page_number=-1)
            old_fp = self._fingerprint(rows)
            navigated = await self._navigate_to_next_page(old_fp)
            if not navigated:
                return False

        return True


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape all laws from the Kosovo Official Gazette (LawInForceList.aspx).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("./data/gazette_scrape"),
        help="Directory to store JSONL output and SQLite state file.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="Maximum pages to scrape (0 = no limit, scrape all).",
    )
    parser.add_argument(
        "--no-headless",
        action="store_true",
        default=False,
        help="Show the browser window (useful for debugging selector issues).",
    )
    parser.add_argument(
        "--slow-mo",
        type=int,
        default=0,
        help="Add N milliseconds delay between Playwright actions (debug mode).",
    )
    parser.add_argument(
        "--delay",
        type=int,
        default=1800,
        help="Inter-page delay in milliseconds (rate limiting).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG level logging.",
    )
    return parser


async def main() -> None:
    parser = _build_arg_parser()
    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
        log.setLevel(logging.DEBUG)

    config = ScraperConfig(
        output_dir=args.output_dir,
        headless=not args.no_headless,
        slow_mo_ms=args.slow_mo,
        max_pages=args.max_pages,
        inter_page_delay_ms=args.delay,
    )

    config.output_dir.mkdir(parents=True, exist_ok=True)
    db_path = config.output_dir / config.db_filename

    state_db = StateDB(db_path)
    log.info("state_db | path=%s", db_path)

    try:
        async with KosovoGazetteScraper(config, state_db) as scraper:
            total = await scraper.run()
        log.info("done | total_new_records=%d", total)
    except KeyboardInterrupt:
        log.info("interrupted | progress saved to %s — re-run to resume", db_path)
    except Exception as exc:
        log.critical("fatal_error | %s", exc, exc_info=True)
        raise
    finally:
        state_db.close()


if __name__ == "__main__":
    asyncio.run(main())
