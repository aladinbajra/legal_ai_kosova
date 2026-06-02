"""
Document parser using Docling for high-fidelity PDF→Markdown conversion.
Handles scanned PDFs via OCR, multi-column layouts, and tables.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Optional

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (
    EasyOcrOptions,
    PdfPipelineOptions,
    TesseractOcrOptions,
)
from docling.document_converter import DocumentConverter, PdfFormatOption

from src.core.exceptions import DocumentParseError
from src.core.observability import get_logger
from src.ingestion.scraper import ScrapedDocument

log = get_logger(__name__)


@dataclass
class ParsedDocument:
    """Parsed document with clean Markdown text and preserved structure."""
    source_url: str
    law_name: str
    law_number: Optional[str]
    gazette_reference: Optional[str]
    date_published: Optional[str]
    legal_domain: Optional[str]
    language: str
    markdown_text: str
    raw_text: str


def _build_pdf_converter() -> DocumentConverter:
    """
    Build a Docling converter configured for Kosovo legal PDFs.
    Uses EasyOCR for scanned documents with Albanian/Serbian text.
    """
    ocr_options = EasyOcrOptions(
        lang=["sq", "sr", "en"],  # Albanian, Serbian, English
        use_gpu=False,             # Set True if GPU available
        confidence_threshold=0.7,
    )

    pipeline_options = PdfPipelineOptions(
        do_ocr=True,               # Always attempt OCR (handles scanned + digital)
        do_table_structure=True,   # Preserve table formatting
        ocr_options=ocr_options,
        # table_structure_options left as default — docling 2.96+ requires a valid
        # BaseTableStructureOptions instance, not None
    )

    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )


def _clean_legal_text(text: str) -> str:
    """Remove artifacts common in scanned legal PDFs."""
    # Remove page numbers like "- 12 -" or "Page 12" at line boundaries
    text = re.sub(r"(?m)^[\-\s]*\d+[\-\s]*$", "", text)
    # Collapse 3+ blank lines to 2
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Remove header/footer repetition patterns (gazette header appears each page)
    text = re.sub(
        r"(GAZETA ZYRTARE E REPUBLIKËS SË KOSOVËS.*?\n){2,}",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )
    return text.strip()


class DocumentParser:
    """
    Parses scraped legal documents into clean, structured Markdown.
    Handles both digital PDFs and scanned (image-based) PDFs.
    """

    def __init__(self) -> None:
        self._converter = _build_pdf_converter()

    def parse(self, scraped_doc: ScrapedDocument) -> ParsedDocument:
        """
        Parse a ScrapedDocument into structured Markdown.
        This is a sync call (Docling is not async-native) — run in thread pool.
        """
        log.info(
            "parser_start",
            url=scraped_doc.source_url,
            content_type=scraped_doc.content_type,
            size_bytes=len(scraped_doc.content),
        )

        try:
            if scraped_doc.content_type == "pdf":
                markdown_text = self._parse_pdf(scraped_doc.content)
            else:
                markdown_text = self._parse_html(scraped_doc.content)
        except Exception as exc:
            raise DocumentParseError(
                f"Failed to parse document from {scraped_doc.source_url}: {exc}"
            ) from exc

        markdown_text = _clean_legal_text(markdown_text)
        raw_text = re.sub(r"[#*`_\[\]\(\)>~]", "", markdown_text)

        log.info(
            "parser_complete",
            url=scraped_doc.source_url,
            markdown_chars=len(markdown_text),
        )

        date_str = (
            scraped_doc.date_published.isoformat()
            if scraped_doc.date_published
            else None
        )

        return ParsedDocument(
            source_url=scraped_doc.source_url,
            law_name=scraped_doc.law_name,
            law_number=scraped_doc.law_number,
            gazette_reference=scraped_doc.gazette_reference,
            date_published=date_str,
            legal_domain=scraped_doc.legal_domain or "general",
            language=scraped_doc.language,
            markdown_text=markdown_text,
            raw_text=raw_text,
        )

    def _parse_pdf(self, content: bytes) -> str:
        """Use Docling to convert PDF bytes to Markdown."""
        # Docling accepts file paths or file-like objects
        result = self._converter.convert(
            source=io.BytesIO(content),
            raises_on_error=True,
        )
        return result.document.export_to_markdown()

    def _parse_html(self, content: bytes) -> str:
        """Convert HTML to clean Markdown via BeautifulSoup."""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(content, "lxml")

        # Remove navigation, headers, footers, scripts
        for tag in soup.find_all(["nav", "header", "footer", "script", "style"]):
            tag.decompose()

        # Try to find the main document content area
        main = (
            soup.find("div", class_=re.compile(r"content|main|document", re.I))
            or soup.find("article")
            or soup.body
        )

        if not main:
            return soup.get_text(separator="\n")

        # Convert common HTML structure to Markdown-like text
        lines: list[str] = []
        for elem in main.find_all(
            ["h1", "h2", "h3", "h4", "p", "li", "table"], recursive=True
        ):
            tag = elem.name
            text = elem.get_text(separator=" ").strip()
            if not text:
                continue
            if tag in ("h1", "h2"):
                lines.append(f"\n## {text}\n")
            elif tag in ("h3", "h4"):
                lines.append(f"\n### {text}\n")
            elif tag == "li":
                lines.append(f"- {text}")
            elif tag == "table":
                lines.append(f"\n{text}\n")
            else:
                lines.append(text)

        return "\n".join(lines)
