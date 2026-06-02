"""
Async Playwright scraper for the Kosovo Official Gazette (gzk.rks-gov.net).
Discovers new PDF/HTML legal documents, downloads them, and returns raw content
with metadata for downstream processing.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import AsyncIterator, Optional
from urllib.parse import urljoin, urlparse

import httpx
from playwright.async_api import Browser, BrowserContext, Page, async_playwright
from tenacity import retry, stop_after_attempt, wait_exponential

from src.core.config import settings
from src.core.exceptions import ScraperError
from src.core.observability import get_logger

log = get_logger(__name__)


@dataclass
class ScrapedDocument:
    """Raw document output from the scraper, before parsing."""
    source_url: str
    content: bytes
    content_type: str          # "pdf" | "html"
    law_name: str
    law_number: Optional[str]
    gazette_reference: Optional[str]
    date_published: Optional[date]
    legal_domain: Optional[str]
    language: str = "sq"       # sq=Albanian, sr=Serbian, en=English


@dataclass
class GazetteListing:
    """A single row from the gazette index page."""
    title: str
    document_url: str
    date_published: Optional[date]
    law_number: Optional[str]
    gazette_reference: Optional[str]
    legal_domain: Optional[str]


# --- Patterns for Kosovo legal document metadata ---
_LAW_NUMBER_RE = re.compile(
    r"(?:Ligji|Ligj|Law|Zakon)\s*(?:Nr\.|No\.?|br\.?)?\s*([\d/\-]+)",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"(\d{2})[./](\d{2})[./](\d{4})")
_GAZETTE_REF_RE = re.compile(r"(?:GZK|Gaz(?:eta)?\s*Zyrtare)\s*/?\s*([\d/\-]+)", re.IGNORECASE)


def _parse_law_number(text: str) -> Optional[str]:
    m = _LAW_NUMBER_RE.search(text)
    return m.group(1).strip() if m else None


def _parse_date(text: str) -> Optional[date]:
    m = _DATE_RE.search(text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def _parse_gazette_ref(text: str) -> Optional[str]:
    m = _GAZETTE_REF_RE.search(text)
    return m.group(1).strip() if m else None


def _infer_legal_domain(title: str) -> str:
    """Heuristic domain classification from title keywords."""
    title_lower = title.lower()
    domain_keywords = {
        "criminal": ["penal", "kriminal", "ndëshkues", "sanksion"],
        "civil": ["civil", "kontrat", "detyrim", "pronësi"],
        "administrative": ["administrativ", "procedur", "shërbim publik"],
        "labor": ["pun", "kontrat pune", "punëtor"],
        "commercial": ["tregtar", "biznes", "kompani", "shoqëri"],
        "constitutional": ["kushtetut", "të drejta themelore"],
        "tax": ["tatim", "taksë", "fisk"],
        "property": ["pronë", "kadastër", "tokë"],
        "family": ["familje", "martesë", "birësim"],
        "environmental": ["mjedis", "ekologji"],
    }
    for domain, keywords in domain_keywords.items():
        if any(kw in title_lower for kw in keywords):
            return domain
    return "general"


class KosovoGazetteScraper:
    """
    Scrapes the Kosovo Official Gazette for new legal documents.

    Uses Playwright to handle JS-rendered pagination, then downloads
    PDF/HTML documents with httpx for reliability.
    """

    def __init__(self) -> None:
        self._semaphore = asyncio.Semaphore(settings.scraper_concurrency)
        self._http_client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "KosovoGazetteScraper":
        self._http_client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=5.0),
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (compatible; LegalAIKosovo/1.0; "
                    "+https://legal-ai.ks/bot)"
                )
            },
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._http_client:
            await self._http_client.aclose()

    async def discover_listings(
        self,
        since: Optional[date] = None,
        max_pages: int = 10,
    ) -> list[GazetteListing]:
        """
        Crawl the gazette index and return document listings.
        If `since` is provided, stops pagination when documents are older.
        """
        log.info("scraper_discover_start", since=str(since), max_pages=max_pages)
        all_listings: list[GazetteListing] = []

        async with async_playwright() as pw:
            # Use installed system Chrome instead of Playwright's bundled Chromium
            # (Playwright browser download fails on this machine — system Chrome works)
            browser: Browser = await pw.chromium.launch(channel="chrome", headless=True)
            context: BrowserContext = await browser.new_context(
                locale="sq-AL",
                timezone_id="Europe/Tirane",
            )
            page: Page = await context.new_page()

            try:
                await page.goto(
                    settings.gazette_laws_url,
                    wait_until="networkidle",
                    timeout=30_000,
                )

                for page_num in range(max_pages):
                    listings = await self._extract_listings_from_page(page)
                    log.debug(
                        "scraper_page_scraped",
                        page=page_num + 1,
                        count=len(listings),
                    )

                    if since:
                        filtered = [
                            l for l in listings
                            if l.date_published is None or l.date_published >= since
                        ]
                        all_listings.extend(filtered)
                        # Stop if we've passed the date cutoff
                        if len(filtered) < len(listings):
                            log.info("scraper_date_cutoff_reached", page=page_num + 1)
                            break
                    else:
                        all_listings.extend(listings)

                    # Try to navigate to next page
                    if not await self._navigate_to_next_page(page):
                        break

                    await asyncio.sleep(settings.scraper_request_delay_ms / 1000.0)

            finally:
                await context.close()
                await browser.close()

        log.info("scraper_discover_complete", total_listings=len(all_listings))
        return all_listings

    async def _extract_listings_from_page(self, page: Page) -> list[GazetteListing]:
        """
        Extract all law listings from the current page DOM.

        The Kosovo Gazette switched from LegalDocumentList.aspx (Telerik RadGrid,
        class=rgMasterTable) to LawInForceList.aspx (plain ASP.NET GridView) around
        mid-2025. The new layout uses bare <tr> rows with cells:
          [0] title + link  [1] law_number  [2] date  [3] gazette_ref
        """
        listings: list[GazetteListing] = []

        # New site: find rows by their ActID anchor; old site: rgRow/rgAltRow
        links = await page.query_selector_all("a[href*='ActID=']")

        for link_el in links:
            try:
                href  = await link_el.get_attribute("href") or ""
                title = (await link_el.inner_text()).strip()
                if not title or not href:
                    continue

                doc_url = urljoin(settings.gazette_base_url, href)

                # Cells in the parent <tr>: [title_cell, law_num, date, gazette_ref]
                cells = await link_el.evaluate("""el => {
                    const tr = el.closest('tr');
                    return tr ? Array.from(tr.querySelectorAll('td')).map(td => td.innerText.trim()) : [];
                }""")

                date_text    = cells[2] if len(cells) > 2 else ""
                gazette_text = cells[3] if len(cells) > 3 else ""

                listings.append(
                    GazetteListing(
                        title=title,
                        document_url=doc_url,
                        date_published=_parse_date(date_text),
                        law_number=_parse_law_number(title),
                        gazette_reference=_parse_gazette_ref(gazette_text) or gazette_text[:50],
                        legal_domain=_infer_legal_domain(title),
                    )
                )
            except Exception as exc:
                log.warning("scraper_row_parse_error", error=str(exc))
                continue

        return listings

    async def _navigate_to_next_page(self, page: Page) -> bool:
        """
        Click the 'next page' link. Returns False if no next page exists.

        LawInForceList.aspx uses ASP.NET PostBack pagination — the "next" control
        is a plain <a> whose href is javascript:__doPostBack(...). We locate it by
        checking which numeric page link is NOT the current page.
        """
        # Try both old RadGrid style and new plain GridView style
        next_btn = await page.query_selector(
            "a.rgPageNext:not([disabled]), "
            "a[href*=\"__doPostBack\"][title*='ext'], "
            "a[href*=\"__doPostBack\"][title*='Next']"
        )

        if not next_btn:
            # New site: find the current page number, then click the next one
            current = await page.query_selector("span.pagerCurrentPage, td.pagerCurrentPage, b")
            if current:
                current_text = (await current.inner_text()).strip()
                try:
                    current_num = int(current_text)
                    next_link = await page.query_selector(
                        f"a[href*=\"__doPostBack\"]:text-is('{current_num + 1}')"
                    )
                    if next_link:
                        next_btn = next_link
                except ValueError:
                    pass

        if not next_btn:
            return False

        is_disabled = await next_btn.get_attribute("disabled")
        if is_disabled:
            return False

        await next_btn.click()
        await page.wait_for_load_state("networkidle", timeout=15_000)
        return True

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        reraise=True,
    )
    async def download_document(self, listing: GazetteListing) -> ScrapedDocument:
        """Download a document and return a ScrapedDocument with raw bytes."""
        if not self._http_client:
            raise ScraperError("HTTP client not initialized — use as async context manager")

        async with self._semaphore:
            await asyncio.sleep(settings.scraper_request_delay_ms / 1000.0)

            log.info("scraper_downloading", url=listing.document_url, title=listing.title)

            try:
                response = await self._http_client.get(listing.document_url)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ScraperError(
                    f"HTTP {exc.response.status_code} fetching {listing.document_url}"
                ) from exc

            content_type_header = response.headers.get("content-type", "")
            if "pdf" in content_type_header:
                doc_type = "pdf"
            elif "html" in content_type_header:
                doc_type = "html"
            else:
                # Fall back to URL extension
                path = urlparse(listing.document_url).path.lower()
                doc_type = "pdf" if path.endswith(".pdf") else "html"

            return ScrapedDocument(
                source_url=listing.document_url,
                content=response.content,
                content_type=doc_type,
                law_name=listing.title,
                law_number=listing.law_number,
                gazette_reference=listing.gazette_reference,
                date_published=listing.date_published,
                legal_domain=listing.legal_domain,
            )

    async def stream_new_documents(
        self, since: Optional[date] = None
    ) -> AsyncIterator[ScrapedDocument]:
        """
        High-level async generator: discover → download → yield ScrapedDocument.
        Caller can process each document as it arrives.
        """
        listings = await self.discover_listings(since=since)

        tasks = [
            asyncio.create_task(self.download_document(listing))
            for listing in listings
        ]

        for task in asyncio.as_completed(tasks):
            try:
                doc = await task
                yield doc
            except ScraperError as exc:
                log.error("scraper_download_failed", error=str(exc))
                continue
