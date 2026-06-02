"""
Legal-article-aware chunker.
Splits documents at article (Neni/Član/Article) boundaries rather than
arbitrary character counts, preserving the legal unit of meaning.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Optional

import tiktoken

from src.core.observability import get_logger
from src.ingestion.parser import ParsedDocument

log = get_logger(__name__)

# Token budget per chunk (for text-embedding-3-large, max context is 8191 tokens)
_MAX_TOKENS = 512
_OVERLAP_TOKENS = 64

# --- Multi-language article boundary patterns ---
# Albanian: Neni 1, NENI 1 — Titull
# Serbian: Član 1, ČLAN 1
# English: Article 1, ARTICLE 1
_ARTICLE_PATTERN = re.compile(
    r"(?m)^(?:"
    r"(?:NENI|Neni|neni)\s+(\d+[a-zë]*)"        # Albanian
    r"|(?:ČLAN|Član|član)\s+(\d+[a-zšđžć]*)"     # Serbian
    r"|(?:ARTICLE|Article)\s+(\d+[a-z]*)"         # English
    r")\s*(?:[.–\-])?\s*(?P<title>.*)$"
)

_CHAPTER_PATTERN = re.compile(
    r"(?m)^(?:"
    r"(?:KREU|Kreu)\s+([IVXivx\d]+)"              # Albanian: Kreu I / Kreu 1
    r"|(?:GLAVA|Glava)\s+([IVXivx\d]+)"           # Serbian
    r"|(?:CHAPTER|Chapter)\s+([IVXivx\d]+)"       # English
    r")\s*(?:[.–\-])?\s*(?P<title>.*)$"
)

_PREAMBLE_MARKERS = re.compile(
    r"(?im)^(?:HYRJE|PREAMBULA|PREAMBLE|UVOD|DISPOZITA TË PËRGJITHSHME|"
    r"OPŠTE ODREDBE|GENERAL PROVISIONS)"
)


@dataclass
class LegalChunk:
    """A single chunk of a legal document, aligned to article boundaries."""
    chunk_id: str
    document_hash: str
    source_url: str
    law_name: str
    law_number: Optional[str]
    article_number: Optional[str]
    article_title: Optional[str]
    chapter: Optional[str]
    date_published: Optional[str]
    amendment_status: str
    legal_domain: str
    language: str
    official_gazette_ref: Optional[str]
    text: str
    chunk_index: int
    total_chunks: int        # filled in after all chunks are created


def _tokenize(text: str, encoder: tiktoken.Encoding) -> list[int]:
    return encoder.encode(text)


def _split_by_tokens(
    text: str,
    encoder: tiktoken.Encoding,
    max_tokens: int = _MAX_TOKENS,
    overlap_tokens: int = _OVERLAP_TOKENS,
) -> list[str]:
    """Split long text into token-bounded chunks with overlap."""
    tokens = _tokenize(text, encoder)
    if len(tokens) <= max_tokens:
        return [text]

    chunks: list[str] = []
    start = 0
    while start < len(tokens):
        end = min(start + max_tokens, len(tokens))
        chunk_tokens = tokens[start:end]
        chunks.append(encoder.decode(chunk_tokens))
        if end == len(tokens):
            break
        start = end - overlap_tokens

    return chunks


@dataclass
class _ArticleSection:
    article_number: Optional[str]
    article_title: Optional[str]
    chapter: Optional[str]
    text: str


def _split_into_article_sections(markdown_text: str) -> list[_ArticleSection]:
    """
    Split document text into sections bounded by article boundaries.
    Preserves a running 'current_chapter' for each article.
    """
    lines = markdown_text.split("\n")
    sections: list[_ArticleSection] = []

    current_chapter: Optional[str] = None
    current_article_number: Optional[str] = None
    current_article_title: Optional[str] = None
    current_lines: list[str] = []

    def _flush_section() -> None:
        text = "\n".join(current_lines).strip()
        if text:
            sections.append(
                _ArticleSection(
                    article_number=current_article_number,
                    article_title=current_article_title,
                    chapter=current_chapter,
                    text=text,
                )
            )

    for line in lines:
        chapter_match = _CHAPTER_PATTERN.match(line)
        if chapter_match:
            current_chapter = (
                chapter_match.group(1)
                or chapter_match.group(2)
                or chapter_match.group(3)
            )
            title_part = chapter_match.group("title").strip()
            if title_part:
                current_chapter = f"{current_chapter} — {title_part}"
            current_lines.append(line)
            continue

        article_match = _ARTICLE_PATTERN.match(line)
        if article_match:
            _flush_section()
            current_article_number = (
                article_match.group(1)
                or article_match.group(2)
                or article_match.group(3)
            )
            current_article_title = article_match.group("title").strip() or None
            current_lines = [line]
        else:
            current_lines.append(line)

    _flush_section()

    # If no article boundaries were found, treat whole doc as one section
    if not sections:
        sections.append(
            _ArticleSection(
                article_number=None,
                article_title=None,
                chapter=None,
                text=markdown_text,
            )
        )

    return sections


class LegalChunker:
    """
    Produces LegalChunk objects from a ParsedDocument.
    Strategy:
      1. Split document at article boundaries.
      2. For each article section that exceeds token limit, sub-split with overlap.
      3. Tag every chunk with full legal metadata.
    """

    def __init__(self) -> None:
        self._encoder = tiktoken.encoding_for_model("text-embedding-3-large")

    def chunk(
        self,
        doc: ParsedDocument,
        document_hash: str,
        amendment_status: str = "current",
    ) -> list[LegalChunk]:
        log.info("chunker_start", law_name=doc.law_name, url=doc.source_url)

        article_sections = _split_into_article_sections(doc.markdown_text)

        raw_chunks: list[tuple[_ArticleSection, str]] = []
        for section in article_sections:
            sub_texts = _split_by_tokens(section.text, self._encoder)
            for sub_text in sub_texts:
                raw_chunks.append((section, sub_text))

        total = len(raw_chunks)
        chunks: list[LegalChunk] = []

        for idx, (section, text) in enumerate(raw_chunks):
            chunks.append(
                LegalChunk(
                    chunk_id=str(uuid.uuid4()),
                    document_hash=document_hash,
                    source_url=doc.source_url,
                    law_name=doc.law_name,
                    law_number=doc.law_number,
                    article_number=section.article_number,
                    article_title=section.article_title,
                    chapter=section.chapter,
                    date_published=doc.date_published,
                    amendment_status=amendment_status,
                    legal_domain=doc.legal_domain,
                    language=doc.language,
                    official_gazette_ref=doc.gazette_reference,
                    text=text,
                    chunk_index=idx,
                    total_chunks=total,
                )
            )

        log.info(
            "chunker_complete",
            law_name=doc.law_name,
            articles_found=len(article_sections),
            total_chunks=total,
        )
        return chunks
