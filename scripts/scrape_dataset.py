#!/usr/bin/env python3
"""
Kosovo Official Gazette — Law Index Scraper
============================================
Scrapes https://gzk.rks-gov.net/LawInForceList.aspx (all pages)
and saves every law's metadata to CSV and JSON.

Uses httpx + BeautifulSoup only — no browser required.
Handles ASP.NET __doPostBack pagination by POSTing __VIEWSTATE etc.
"""
from __future__ import annotations

import csv
import json
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

BASE_URL    = "https://gzk.rks-gov.net"
LIST_URL    = f"{BASE_URL}/LawInForceList.aspx"
OUT_DIR     = Path(__file__).parent.parent / "data" / "gazette_scrape"
OUT_CSV     = OUT_DIR / "laws_dataset.csv"
OUT_JSON    = OUT_DIR / "laws_dataset.json"
DELAY_S     = 1.0          # polite delay between page requests

@dataclass
class LawRecord:
    act_id:         str
    title:          str
    act_number:     str
    date_published: str   # original DD.MM.YYYY
    date_iso:       str   # converted to YYYY-MM-DD
    gazette_number: str
    detail_url:     str   # full URL to ActDetail.aspx

# ── Helpers ──────────────────────────────────────────────────────────────────

CLIENT = httpx.Client(
    verify=False,
    follow_redirects=True,
    timeout=30,
    headers={
        "User-Agent": "Mozilla/5.0 (compatible; research-bot/1.0)",
        "Accept-Language": "sq,en;q=0.9",
    },
)

def _to_iso(date_str: str) -> str:
    """Convert DD.MM.YYYY → YYYY-MM-DD. Returns original string on failure."""
    try:
        return datetime.strptime(date_str.strip(), "%d.%m.%Y").strftime("%Y-%m-%d")
    except ValueError:
        return date_str

def _extract_viewstate(soup: BeautifulSoup) -> dict[str, str]:
    """Pull every hidden ASP.NET field needed for POST."""
    fields = {}
    for hidden_id in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        tag = soup.find("input", {"id": hidden_id})
        if tag:
            fields[hidden_id] = tag.get("value", "")
    return fields

def _find_next_target(soup: BeautifulSoup) -> str | None:
    """Return the __doPostBack target for 'next page', or None if on last page."""
    for a in soup.find_all("a", href=True):
        m = re.search(r"__doPostBack\('([^']+)','([^']*)'\)", a.get("href", ""))
        if m:
            target, arg = m.group(1), m.group(2)
            label = a.get_text(strip=True).lower()
            # Albanian "e ardhmja" = next, English "next", also plain page numbers
            if "next" in target.lower() or "lbnext" in target.lower():
                return target
            if label in ("e ardhmja", "next", "naprijed", ">>", ">"):
                return target
    return None

def _find_last_target(soup: BeautifulSoup) -> str | None:
    for a in soup.find_all("a", href=True):
        m = re.search(r"__doPostBack\('([^']+)','([^']*)'\)", a.get("href", ""))
        if m:
            target = m.group(1)
            label = a.get_text(strip=True).lower()
            if "lblast" in target.lower() or label in ("e fundit", "last", ">>|", "..."):
                return target
    return None

def _parse_rows(soup: BeautifulSoup) -> list[LawRecord]:
    """Extract all law rows from the main grid table."""
    records: list[LawRecord] = []
    table = soup.find("table", {"id": "MainContent_gvLawInForce"})
    if not table:
        return records

    for row in table.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < 4:
            continue

        link_tag = cells[0].find("a", href=True)
        if not link_tag:
            continue

        href    = link_tag["href"]                 # e.g. ActDetail.aspx?ActID=120034
        title   = cells[0].get_text(separator=" ", strip=True)
        act_num = cells[1].get_text(strip=True)
        date    = cells[2].get_text(strip=True)
        gaz_num = cells[3].get_text(strip=True)

        m = re.search(r"ActID=(\d+)", href, re.I)
        act_id = m.group(1) if m else href

        records.append(LawRecord(
            act_id         = act_id,
            title          = title,
            act_number     = act_num,
            date_published = date,
            date_iso       = _to_iso(date),
            gazette_number = gaz_num,
            detail_url     = f"{BASE_URL}/{href.lstrip('/')}",
        ))
    return records

def _post_page(viewstate: dict[str, str], target: str) -> tuple[BeautifulSoup, bytes]:
    """POST to advance to the next grid page."""
    form_data = {
        **viewstate,
        "__EVENTTARGET":   target,
        "__EVENTARGUMENT": "",
        "__LASTFOCUS":     "",
    }
    r = CLIENT.post(LIST_URL, data=form_data)
    r.raise_for_status()
    return BeautifulSoup(r.content, "lxml"), r.content


# ── Main scrape loop ──────────────────────────────────────────────────────────

def scrape_all() -> list[LawRecord]:
    all_records: list[LawRecord] = []
    seen_ids: set[str] = set()

    # ── Page 1 (GET) ──────────────────────────────────────────────────────────
    print("Fetching page 1 …")
    r1 = CLIENT.get(LIST_URL)
    r1.raise_for_status()
    soup = BeautifulSoup(r1.content, "lxml")

    # First go to the LAST page to find total page count
    last_target = _find_last_target(soup)
    if last_target:
        print("Jumping to last page to discover total …")
        vs = _extract_viewstate(soup)
        last_soup, _ = _post_page(vs, last_target)

        # Find the current page number from pager (the bold/selected page)
        # ASP.NET GridView: the selected page is a <span> not a link
        pager_spans = last_soup.find_all("span")
        last_page_num = None
        for span in pager_spans:
            txt = span.get_text(strip=True)
            if txt.isdigit():
                last_page_num = int(txt)

        if last_page_num:
            print(f"Total pages: {last_page_num}")
        else:
            print("Could not determine total pages from last page, continuing anyway")

    # ── Scrape from page 1 forward ────────────────────────────────────────────
    print("\nScraping page 1 …")
    rows = _parse_rows(soup)
    for rec in rows:
        if rec.act_id not in seen_ids:
            seen_ids.add(rec.act_id)
            all_records.append(rec)
    print(f"  Page 1: {len(rows)} laws  (total so far: {len(all_records)})")

    page_num = 1
    while True:
        vs = _extract_viewstate(soup)
        next_target = _find_next_target(soup)

        if not next_target:
            print("No 'next page' link found — reached last page.")
            break

        page_num += 1
        time.sleep(DELAY_S)

        print(f"Scraping page {page_num} …", end="", flush=True)
        try:
            soup, _ = _post_page(vs, next_target)
        except Exception as exc:
            print(f"  ERROR: {exc} — stopping.")
            break

        rows = _parse_rows(soup)
        if not rows:
            print("  Empty page — stopping.")
            break

        new = 0
        for rec in rows:
            if rec.act_id not in seen_ids:
                seen_ids.add(rec.act_id)
                all_records.append(rec)
                new += 1

        print(f"  {new} new laws  (total: {len(all_records)})")

        # Loop guard: if we're getting 0 new rows we've cycled
        if new == 0:
            print("  No new laws on this page — stopping.")
            break

    return all_records


def save(records: list[LawRecord]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # ── CSV ──────────────────────────────────────────────────────────────────
    fieldnames = list(asdict(records[0]).keys())
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for rec in records:
            writer.writerow(asdict(rec))
    print(f"\nCSV saved → {OUT_CSV}  ({len(records)} rows)")

    # ── JSON ─────────────────────────────────────────────────────────────────
    payload = {
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "source":     LIST_URL,
        "total":      len(records),
        "laws":       [asdict(r) for r in records],
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"JSON saved → {OUT_JSON}")


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")   # suppress SSL InsecureRequestWarning

    t0 = time.time()
    print("=" * 60)
    print("Kosovo Official Gazette — Law Index Scraper")
    print("=" * 60)

    records = scrape_all()

    print(f"\nTotal laws scraped: {len(records)}")
    save(records)

    elapsed = time.time() - t0
    print(f"\nDone in {elapsed:.1f}s")
    print(f"\nSample (first 3):")
    for r in records[:3]:
        print(f"  [{r.act_id}] {r.title[:70]}...")
        print(f"         Act: {r.act_number}  Date: {r.date_iso}  Gazette: {r.gazette_number}")
