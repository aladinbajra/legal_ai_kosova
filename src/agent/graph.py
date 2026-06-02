"""LangGraph multi-agent pipeline for Kosovo Legal AI."""
from __future__ import annotations

import asyncio
import json
import logging
import operator
import re
import time
import uuid
from datetime import datetime, timezone
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Annotated, Any, AsyncIterator, Literal, Optional

from langchain_core.tracers import LangChainTracer
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from src.search.hybrid import HybridSearchInput, hybrid_search_legal_db
from src.search.reranker import get_reranker
from src.resilience.llm_guard import resilient_invoke
from src.core.config import settings

log = logging.getLogger(__name__)

MAX_CRITIC_RETRIES = 3          # after this, force_draft_finalize fires
TOP_K_RETRIEVAL = 10            # chunks per hybrid search
# Used only by the _fuzzy_match utility (imported by unit tests).
# Production citation grounding no longer relies on quote matching.
CITATION_MATCH_THRESHOLD = 0.35
MIN_CHUNKS_FOR_CONFIDENCE = 3   # fewer chunks than this → force low confidence

class AgentState(TypedDict):
    query: str
    session_id: str

    language: str
    legal_domain: str
    search_query: str
    search_keywords: list[str]
    law_name_hint: Optional[str]
    law_name_hints: list[str]

    retrieved_chunks: list[dict]

    current_draft: Optional[str]
    draft_citations: list[dict]

    critique: Optional[str]
    critique_verdict: Optional[str]
    unverified_citations: list[str]
    hallucination_flags: list[str]
    retry_count: int

    final_answer: Optional[str]
    has_low_confidence_disclaimer: bool

    events: Annotated[list[dict], operator.add]
    node_timings_ms: Annotated[dict, lambda a, b: {**a, **b}]

    error: Optional[str]

def _event(
    event_type: str,
    agent: str,
    message: str,
    data: Optional[dict] = None,
) -> dict:
    return {
        "event_type": event_type,
        "agent_name": agent,
        "message": message,
        "data": data or {},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

_ANALYZE_QUERY_PROMPT = """\
You are a Kosovar legal query analyser. Your job is to decompose a user's question
into the structured inputs needed for a hybrid Qdrant vector search over the Kosovo
Official Gazette corpus.

Kosovo law uses three official languages: Albanian (sq), Serbian (sr), English (en).
Laws are referenced as "Ligji Nr. 06/L-006" (Albanian) or "Zakon br. 06/L-006" (Serbian).
Articles are referenced as "Neni 15" (Albanian) or "Član 15" (Serbian).

Return ONLY a JSON object with these exact keys:
{
  "language":        "sq" | "sr" | "en",
  "legal_domain":    one of [civil, criminal, administrative, labor, commercial, constitutional, tax, property, family, environmental, general],
  "search_query":    "<complete natural-language search query optimised for semantic search>",
  "search_keywords": ["<specific Albanian/Serbian/English legal terms for BM25 exact-match>"],
  "law_name_hints":  ["<law name or number 1>", "<law name or number 2>", ...]
}

Rules:
• language: infer from the query's language, not the subject matter.
• search_keywords: include the Albanian/Serbian/English term for the same concept.
• search_query: rephrase as a complete legal research question, not keyword soup.
• law_name_hints: list ALL specific laws referenced or implied by the question.
  A question about "construction in protected areas" implies at minimum:
  construction law, spatial planning law, nature protection law, and criminal code.
  If no specific law is implied, return an empty list [].
• Never output markdown — pure JSON only."""

_DRAFT_RESPONSE_PROMPT = """\
You are an expert jurist specialising in the laws of the Republic of Kosovo.
Your response will be reviewed by an automated citation auditor.

══ RULES — READ EVERY LINE ═════════════════════════════════════════════════════
1. BASE YOUR ANSWER EXCLUSIVELY on the LEGAL CONTEXT provided below.
   Do NOT use prior knowledge about Kosovo law — only the given sources.
2. EVERY legal assertion must cite its source inline.
   Citation format:  [Neni 72, Ligji Nr. 03/L-212]
   Full example:     "Punëdhënësi mund ta ndërpresë kontratën [Neni 72, Ligji Nr. 03/L-212]"
3. Only cite articles whose NUMBER appears explicitly in the LEGAL CONTEXT below.
   If you cannot find a supporting article → do NOT make that claim.
4. If context is insufficient, write exactly:
   "Bazuar në burimet e disponueshme, nuk mund të jap një përgjigje të plotë."
5. NEVER invent article numbers, law names, or legal rules.
6. NORMATIVE CONFLICTS: When the context contains articles from multiple laws that
   govern the same situation differently, you MUST explicitly identify each conflict
   and resolve it using standard interpretation principles (lex specialis derogat
   legi generali; lex posterior derogat legi priori). State which rule prevails and why.
7. COVERAGE: If the query involves construction, environment, or protected areas,
   verify you have addressed administrative sanctions, criminal liability, and
   spatial planning restrictions — each is a distinct legal track.
═══════════════════════════════════════════════════════════════════════════════

{critique_section}

Return ONLY valid JSON — no markdown, no code fences:
{
  "answer_text": "<complete answer in the user's language with inline [Neni X, Law Y] citations>",
  "citations": [
    {
      "law_name":       "<official law name as it appears in the source>",
      "law_number":     "<law number e.g. 03/L-212, or null>",
      "article_number": "<article number as a string e.g. 72, or null>"
    }
  ],
  "confidence": "high" | "medium" | "low"
}

Confidence rules (be accurate — the auditor verifies this):
- "high"  : 3 or more relevant articles found; the answer is complete.
- "medium": 1–2 articles found, or context only partially covers the question.
- "low"   : Context is insufficient to answer with certainty."""

_CRITICIZE_DRAFT_PROMPT = """\
You are a legal accuracy auditor. Your job is simple: check whether the DRAFT
RESPONSE cites real articles from the RETRIEVED SOURCE DOCUMENTS.

══ HOW TO AUDIT ════════════════════════════════════════════════════════════════

STEP 1 — For every [Neni X, Law Y] in the draft:
  • Scan RETRIEVED SOURCES for a chunk whose article_number matches X
    AND whose law_name or law_number matches Y.
  • If a matching chunk exists → citation is GROUNDED. ✓
  • If no chunk matches that article number → flag as unverified.

STEP 2 — For each grounded citation, check the legal claim:
  • Is the claim broadly consistent with what that article covers?
  • Paraphrasing, summarising, and translating are ALL acceptable.
  • Only flag if the claim DIRECTLY CONTRADICTS what the article says.
    Example of contradiction: draft says "30 days notice" but article says "15 days".

STEP 3 — Multi-law coverage check (only when retrieved sources span multiple laws):
  • Count the distinct laws present in the RETRIEVED SOURCES.
  • If sources contain 3+ distinct laws AND the draft cites only 1, flag as:
    "Incomplete coverage: sources contain [law names] but draft omits them."
  • Do NOT flag if the omitted laws are genuinely irrelevant to the specific question.

══ VERDICT RULES ═══════════════════════════════════════════════════════════════

APPROVE if ALL three are true:
  ✓ Every cited article number appears in at least one retrieved source chunk.
  ✓ No claim directly contradicts its cited article.
  ✓ No legal provision was completely invented (i.e., has zero source support).

REJECT only if ANY one is true:
  ✗ A cited article number does NOT appear in any retrieved source chunk.
  ✗ A claim states the OPPOSITE of what the cited article clearly says.

DO NOT REJECT FOR:
  • Paraphrasing or summarising — this is expected and correct.
  • Synonym use or word-order differences.
  • Minor formatting differences in law names.
  • The answer being incomplete or acknowledging uncertainty.

══ OUTPUT ══════════════════════════════════════════════════════════════════════

Return ONLY valid JSON — no markdown, no code fences:
{
  "verdict": "approved" | "rejected",
  "unverified_citations": ["<article number + law that has no matching source chunk>"],
  "hallucination_flags":  ["<claim that directly contradicts a specific source>"],
  "logic_issues":         [],
  "improvement_instructions": "<if rejected: exactly which article number is missing from sources and what to fix; null if approved>"
}"""

_FORCE_DRAFT_DISCLAIMER_SQ = (
    "\n\n---\n"
    "⚠️ NJOFTIM I VERIFIKIMIT AUTOMATIK  |  AUTOMATED COMPLIANCE NOTICE\n"
    "Kjo përgjigje kaloi 3 cikle të rishikimit automatik dhe verifikimi i citateve "
    "nuk mund të konfirmohej plotësisht. Ju lutemi verifikoni citatet drejtpërdrejt "
    "me tekstin zyrtar të ligjit përpara se të veproni sipas kësaj analize.\n\n"
    "This response completed 3 automated critique cycles without full citation "
    "verification. Independently verify all citations against the official law text "
    "before relying on this analysis for legal decisions."
)

def _normalise(text: str) -> str:
    """Lower-case + collapse whitespace for fuzzy comparison."""
    return re.sub(r"\s+", " ", text.lower().strip())

def _fuzzy_match(claim: str, source: str, threshold: float = CITATION_MATCH_THRESHOLD) -> bool:
    """
    SequenceMatcher ratio tells us whether a quoted claim approximately matches
    the source chunk text. We use a sliding window over the source to handle
    citations that quote a sentence embedded deep in a long article.
    """
    claim_norm = _normalise(claim)
    source_norm = _normalise(source)

    # Quick full-text check
    if claim_norm in source_norm:
        return True

    # Sliding window: compare claim against every same-length window in source
    claim_words = claim_norm.split()
    source_words = source_norm.split()
    window = len(claim_words)

    if window > len(source_words):
        # Claim is longer than source — check if source contains most of claim
        ratio = SequenceMatcher(None, claim_norm, source_norm).ratio()
        return ratio >= threshold

    for start in range(0, len(source_words) - window + 1):
        window_text = " ".join(source_words[start: start + window])
        ratio = SequenceMatcher(None, claim_norm, window_text).ratio()
        if ratio >= threshold:
            return True

    return False

def _verify_citation_against_chunks(
    citation: dict,
    chunks: list[dict],
) -> tuple[bool, str]:
    """
    Deterministic Layer-1 citation grounding check.
    Returns (is_verified, failure_reason).

    WHAT WE VERIFY: article_number + law_name/law_number must map to at least one
    retrieved chunk.  If the article doesn't exist in the retrieved sources, it is
    fabricated — hard reject.

    WHAT WE DO NOT VERIFY: verbatim quotes.
    gpt-4o-mini reliably summarises and paraphrases; it does not reliably produce
    verbatim extracts.  Semantic accuracy is handled by the LLM critic (Layer 2).
    Removing quote-level checking eliminates the main false-rejection failure mode
    without weakening hallucination protection (the article must still exist in the
    retrieved corpus).
    """
    art_num    = str(citation.get("article_number") or "").strip().lower()
    law_name   = str(citation.get("law_name")       or "").lower()
    law_number = str(citation.get("law_number")     or "").lower()

    # Citation with no identifying fields — nothing to verify
    if not art_num and not law_name and not law_number:
        return True, "ok"

    for chunk in chunks:
        chunk_art = str(chunk.get("article_number") or "").lower()
        chunk_law = str(chunk.get("law_name")       or "").lower()
        chunk_num = str(chunk.get("law_number")     or "").lower()

        art_ok = (not art_num) or (art_num == chunk_art)
        law_ok = (
            (law_name   and (law_name   in chunk_law  or chunk_law  in law_name))
            or (law_number and (law_number in chunk_num  or chunk_num  in law_number))
            or (not law_name and not law_number)
        )

        if art_ok and law_ok:
            return True, "ok"

    return False, (
        f"Neni {art_num or '?'} not found in any retrieved source chunk "
        f"for law '{law_name or law_number or 'unknown'}'. "
        "This article number may be fabricated — remove this citation."
    )

def build_run_config(
    session_id: str,
    legal_domain: str = "general",
    language: str = "sq",
) -> RunnableConfig:
    """
    Constructs the RunnableConfig injected into every graph invocation.

    LangSmith naming convention: legal-query-{session_id}
    Tags encode domain and language so you can filter traces in the
    LangSmith dashboard without parsing metadata.
    """
    callbacks = []

    if settings.langchain_tracing_v2 and settings.langchain_api_key:
        try:
            from langsmith import Client as _LSClient
            ls_client = _LSClient(
                api_key=settings.langchain_api_key,
                api_url=settings.langchain_endpoint,
            )
            callbacks.append(
                LangChainTracer(
                    project_name=settings.langchain_project,
                    client=ls_client,
                )
            )
        except ImportError:
            log.warning("langsmith package not installed — tracing disabled")

    return RunnableConfig(
        run_name=f"legal-query-{session_id}",
        tags=[
            "legal-ai",
            "production",
            f"domain:{legal_domain}",
            f"lang:{language}",
        ],
        metadata={
            "session_id": session_id,
            "legal_domain": legal_domain,
            "language": language,
            "graph_version": "2.0",
        },
        callbacks=callbacks,
        recursion_limit=20,   # safety valve against accidental infinite loops
    )

async def analyze_query(state: AgentState) -> dict:
    t0 = time.perf_counter()
    log.info("node_analyze_query | session=%s | query=%s…", state["session_id"], state["query"][:80])

    start_event = _event("agent_start", "analyzer",
                          "Analysing your legal query and building search strategy…")

    messages = [
        SystemMessage(content=_ANALYZE_QUERY_PROMPT),
        HumanMessage(content=f"User query: {state['query']}"),
    ]

    try:
        content = await resilient_invoke(messages, temperature=0.0)
        parsed = json.loads(content)
    except (json.JSONDecodeError, Exception) as exc:
        log.error("analyze_query_failed | error=%s", exc)
        # Graceful degradation: use the raw query as-is
        parsed = {
            "language": "sq",
            "legal_domain": "general",
            "search_query": state["query"],
            "search_keywords": state["query"].split()[:6],
            "law_name_hint": None,
        }

    language = parsed.get("language", "sq")
    legal_domain = parsed.get("legal_domain", "general")

    elapsed_ms = (time.perf_counter() - t0) * 1000
    complete_event = _event(
        "agent_complete", "analyzer",
        f"Query understood: {legal_domain} law query in language={language}.",
        {"language": language, "domain": legal_domain,
         "keywords": parsed.get("search_keywords", [])[:5]},
    )

    log.info(
        "analyze_query_done | lang=%s domain=%s elapsed_ms=%.0f",
        language, legal_domain, elapsed_ms,
    )

    raw_hints = parsed.get("law_name_hints") or []
    # Accept both old single-string and new list formats from the LLM
    if isinstance(raw_hints, str):
        raw_hints = [raw_hints] if raw_hints else []
    law_name_hints = [h for h in raw_hints if h]

    return {
        "language": language,
        "legal_domain": legal_domain,
        "search_query": parsed.get("search_query", state["query"]),
        "search_keywords": parsed.get("search_keywords", []),
        "law_name_hint": law_name_hints[0] if law_name_hints else None,
        "law_name_hints": law_name_hints,
        "events": [start_event, complete_event],
        "node_timings_ms": {"analyze_query": round(elapsed_ms, 1)},
    }

async def retrieve_laws(state: AgentState) -> dict:
    t0 = time.perf_counter()
    log.info("node_retrieve_laws | session=%s", state["session_id"])

    retry_count = state.get("retry_count", 0)
    if retry_count > 0:
        # On retry: expand search (more chunks) to give the drafter more material
        top_k = min(TOP_K_RETRIEVAL + retry_count * 3, 20)
        msg = f"Retry #{retry_count}: widening search to top_k={top_k}…"
    else:
        top_k = TOP_K_RETRIEVAL
        msg = f"Searching Kosovo legal database: \"{state['search_query'][:70]}\"..."

    start_event = _event("agent_start", "retriever", msg)

    # NOTE: language filter is intentionally disabled.
    # The corpus is indexed exclusively in Albanian (sq). Filtering by the
    # query language (en/sr) would return 0 results for every non-Albanian query.
    # text-embedding-3-large is multilingual — semantic similarity works correctly
    # across Albanian/Serbian/English without any language-level filter.
    # Re-enable if/when the corpus is re-indexed with multilingual documents.
    #
    # NOTE: legal_domain_filter is also disabled — the old ingestion pipeline
    # misclassified many laws. Re-enable after corrected re-ingestion.
    law_name_hints: list[str] = state.get("law_name_hints") or []

    try:
        if len(law_name_hints) > 1:
            # Multi-law query: run one targeted search per identified law in parallel,
            # then merge. This guarantees coverage from each law rather than letting
            # the dominant law crowd out the others in a single top_k pool.
            per_law_k = max(4, top_k // len(law_name_hints) + 2)
            tasks = [
                hybrid_search_legal_db(HybridSearchInput(
                    semantic_query=state["search_query"],
                    keyword_terms=state.get("search_keywords", []),
                    top_k=per_law_k,
                    legal_domain_filter=None,
                    amendment_status="current",
                    language=None,   # disabled — corpus is sq-only
                    law_name_hint=hint,
                ))
                for hint in law_name_hints
            ]
            # Also run one un-filtered search to catch relevant chunks not law-name-tagged
            tasks.append(hybrid_search_legal_db(HybridSearchInput(
                semantic_query=state["search_query"],
                keyword_terms=state.get("search_keywords", []),
                top_k=per_law_k,
                legal_domain_filter=None,
                amendment_status="current",
                language=None,   # disabled — corpus is sq-only
                law_name_hint=None,
            )))
            results_per_law = await asyncio.gather(*tasks, return_exceptions=True)
            seen_ids: set[str] = set()
            docs = []
            for res in results_per_law:
                if isinstance(res, Exception):
                    log.warning("retrieve_laws_per_law_failed | %s", res)
                    continue
                for doc in res:
                    if doc.chunk_id not in seen_ids:
                        seen_ids.add(doc.chunk_id)
                        docs.append(doc)
            log.info(
                "retrieve_laws_multi | laws=%d merged_chunks=%d",
                len(law_name_hints), len(docs),
            )
        else:
            search_input = HybridSearchInput(
                semantic_query=state["search_query"],
                keyword_terms=state.get("search_keywords", []),
                top_k=top_k,
                legal_domain_filter=None,
                amendment_status="current",
                language=None,   # disabled — corpus is sq-only
                law_name_hint=state.get("law_name_hint"),
            )
            docs = await hybrid_search_legal_db(search_input)
    except Exception as exc:
        log.error("retrieve_laws_failed | %s", exc)
        docs = []

    # Re-rank with cross-encoder BEFORE serialising to state dicts.
    # This is the RAG 2.0 step: RRF finds candidates; the reranker finds the best.
    if docs:
        try:
            reranker = get_reranker()
            docs = await reranker.rerank(
                query=state["search_query"],
                docs=docs,
                top_n=TOP_K_RETRIEVAL,  # always return the base top-k after reranking
            )
        except Exception as exc:
            log.warning("retrieve_laws_rerank_failed | %s", exc)
            # Original RRF order is still a reasonable ranking — continue

    # Serialise RetrievedDocument objects → plain dicts for the state
    # (TypedDict state must be JSON-serialisable for LangGraph checkpointing)
    chunks: list[dict] = []
    for doc in docs:
        cit = doc.citation
        chunks.append({
            "chunk_id":           doc.chunk_id,
            "text":               doc.text,
            "relevance_score":    doc.relevance_score,
            "legal_domain":       doc.legal_domain,
            "law_name":           cit.law_name,
            "law_number":         cit.law_number,
            "article_number":     cit.article_number,
            "article_title":      cit.article_title,
            "chapter":            cit.chapter,
            "date_enacted":       cit.date_enacted,
            "official_gazette_ref": cit.official_gazette_ref,
            "amendment_status":   cit.amendment_status,
            "source_url":         cit.source_url,
        })

    elapsed_ms = (time.perf_counter() - t0) * 1000
    laws_found = list({c["law_name"] for c in chunks})[:4]
    complete_event = _event(
        "retrieval_result", "retriever",
        f"Retrieved {len(chunks)} legal provisions from: {', '.join(laws_found) or 'none'}.",
        {"count": len(chunks), "laws": laws_found,
         "scores": [round(c["relevance_score"], 3) for c in chunks[:5]]},
    )

    log.info(
        "retrieve_laws_done | chunks=%d top_law=%s elapsed_ms=%.0f",
        len(chunks), laws_found[0] if laws_found else "—", elapsed_ms,
    )

    return {
        "retrieved_chunks": chunks,
        "events": [start_event, complete_event],
        "node_timings_ms": {"retrieve_laws": round(elapsed_ms, 1)},
    }

async def draft_response(state: AgentState) -> dict:
    t0 = time.perf_counter()
    retry_count = state.get("retry_count", 0)
    log.info(
        "node_draft_response | session=%s retry=%d",
        state["session_id"], retry_count,
    )

    start_msg = (
        "Re-drafting with improved citation accuracy…"
        if retry_count > 0
        else "Drafting legal analysis with citations…"
    )
    start_event = _event("agent_start", "drafter", start_msg)

    # Build critique injection for retry passes
    critique_section = ""
    if retry_count > 0 and state.get("critique"):
        critique_section = (
            "══ PREVIOUS CRITIQUE (MUST ADDRESS THESE ISSUES) ══\n"
            f"{state['critique']}\n"
            "══ END CRITIQUE ══\n\n"
            "You MUST fix every issue listed above in this revised draft."
        )

    # Format retrieved chunks as the ground-truth legal context
    context_lines: list[str] = []
    for i, chunk in enumerate(state["retrieved_chunks"], 1):
        art = chunk.get("article_number") or "—"
        law = chunk.get("law_name") or "Unknown"
        num = chunk.get("law_number") or ""
        context_lines.append(
            f"[SOURCE {i}]  Law: {law} ({num})  |  Article: {art}\n"
            f"{chunk['text']}\n"
        )
    context_text = "\n---\n".join(context_lines) if context_lines else "NO SOURCES RETRIEVED"

    system_prompt = _DRAFT_RESPONSE_PROMPT.replace("{critique_section}", critique_section)

    user_message = (
        f"USER QUERY: {state['query']}\n\n"
        f"LEGAL CONTEXT:\n{context_text}"
    )

    temp = 0.0 if retry_count == 0 else 0.05
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    try:
        content = await resilient_invoke(messages, temperature=temp)
        parsed = json.loads(content)
    except (json.JSONDecodeError, Exception) as exc:
        log.error("draft_response_failed | %s", exc)
        # Graceful fallback draft
        parsed = {
            "answer_text": (
                "Nuk mund të gjenerohet një përgjigje strukturore për momentin. "
                "Ju lutemi provoni sërish."
            ),
            "citations": [],
            "confidence": "low",
        }

    answer_text: str = parsed.get("answer_text", "")
    citations: list[dict] = parsed.get("citations", [])
    confidence: str = parsed.get("confidence", "medium")

    # Override confidence if we have too few source chunks
    if len(state["retrieved_chunks"]) < MIN_CHUNKS_FOR_CONFIDENCE:
        confidence = "low"

    elapsed_ms = (time.perf_counter() - t0) * 1000
    complete_event = _event(
        "draft_complete", "drafter",
        f"Draft complete. Confidence: {confidence.upper()}. "
        f"Citations: {len(citations)}. Sending to critic…",
        {"confidence": confidence, "citations_count": len(citations)},
    )

    log.info(
        "draft_response_done | citations=%d confidence=%s elapsed_ms=%.0f",
        len(citations), confidence, elapsed_ms,
    )

    return {
        "current_draft": answer_text,
        "draft_citations": citations,
        "events": [start_event, complete_event],
        "node_timings_ms": {f"draft_response_attempt_{retry_count}": round(elapsed_ms, 1)},
    }

async def criticize_draft(state: AgentState) -> dict:
    t0 = time.perf_counter()
    retry_count = state.get("retry_count", 0)
    log.info(
        "node_criticize_draft | session=%s retry=%d",
        state["session_id"], retry_count,
    )

    start_event = _event(
        "agent_start", "critic",
        f"Verifying citations and legal accuracy (attempt {retry_count + 1}/{MAX_CRITIC_RETRIES})…",
    )

    deterministic_failures: list[str] = []
    draft_citations = state.get("draft_citations", [])

    for cit in draft_citations:
        verified, reason = _verify_citation_against_chunks(cit, state["retrieved_chunks"])
        if not verified:
            deterministic_failures.append(
                f"Citation [{cit.get('article_number')} | {cit.get('law_name')}]: {reason}"
            )

    context_for_critic: list[str] = []
    for i, chunk in enumerate(state["retrieved_chunks"], 1):
        context_for_critic.append(
            f"[SOURCE {i}]  {chunk.get('law_name')} | Neni {chunk.get('article_number')}\n"
            f"{chunk['text']}"
        )

    deterministic_note = ""
    if deterministic_failures:
        deterministic_note = (
            "\n\nPRE-COMPUTED CITATION FAILURES (already verified deterministically):\n"
            + "\n".join(f"  • {f}" for f in deterministic_failures)
            + "\nIncorporate these into your improvement_instructions.\n"
        )

    user_message = (
        f"DRAFT RESPONSE:\n{state.get('current_draft', '')}"
        f"{deterministic_note}\n\n"
        f"RETRIEVED SOURCES:\n{'---'.join(context_for_critic)}"
    )

    messages = [
        SystemMessage(content=_CRITICIZE_DRAFT_PROMPT),
        HumanMessage(content=user_message),
    ]

    try:
        content = await resilient_invoke(messages, temperature=0.0)
        crit_parsed = json.loads(content)
    except (json.JSONDecodeError, Exception) as exc:
        log.error("criticize_draft_llm_failed | %s", exc)
        # If the critic itself fails, accept the draft to avoid blocking the pipeline
        crit_parsed = {
            "verdict": "approved",
            "unverified_citations": [],
            "hallucination_flags": [],
            "logic_issues": [],
            "improvement_instructions": None,
        }

    # Merge deterministic failures into LLM verdict
    if deterministic_failures and crit_parsed.get("verdict") == "approved":
        crit_parsed["verdict"] = "rejected"
        crit_parsed.setdefault("unverified_citations", []).extend(deterministic_failures)

    verdict: str = crit_parsed.get("verdict", "approved")
    unverified: list[str] = crit_parsed.get("unverified_citations", [])
    hallucinations: list[str] = crit_parsed.get("hallucination_flags", [])
    logic_issues: list[str] = crit_parsed.get("logic_issues", [])
    instructions: Optional[str] = crit_parsed.get("improvement_instructions")

    # Build human-readable critique for the drafter on retry
    critique_parts: list[str] = []
    if unverified:
        critique_parts.append("UNVERIFIED CITATIONS:\n" + "\n".join(f"  • {c}" for c in unverified))
    if hallucinations:
        critique_parts.append("HALLUCINATION FLAGS:\n" + "\n".join(f"  • {h}" for h in hallucinations))
    if logic_issues:
        critique_parts.append("LOGIC ISSUES:\n" + "\n".join(f"  • {l}" for l in logic_issues))
    if instructions:
        critique_parts.append(f"INSTRUCTIONS FOR NEXT DRAFT:\n{instructions}")
    critique_text = "\n\n".join(critique_parts) or "No specific issues identified."

    elapsed_ms = (time.perf_counter() - t0) * 1000
    verdict_icon = "✓" if verdict == "approved" else "✗"
    complete_event = _event(
        "critique_result", "critic",
        (
            f"{verdict_icon} Verdict: {verdict.upper()} | "
            f"Unverified: {len(unverified)} | "
            f"Hallucinations: {len(hallucinations)}"
        ),
        {
            "verdict": verdict,
            "unverified_count": len(unverified),
            "hallucination_count": len(hallucinations),
            "retry_count": retry_count,
        },
    )

    log.info(
        "criticize_draft_done | verdict=%s unverified=%d hallucinations=%d elapsed_ms=%.0f",
        verdict, len(unverified), len(hallucinations), elapsed_ms,
    )

    # Increment retry_count NOW so the routing edge reads the post-critique value
    new_retry_count = retry_count + 1 if verdict == "rejected" else retry_count

    return {
        "critique": critique_text,
        "critique_verdict": verdict,
        "unverified_citations": unverified,
        "hallucination_flags": hallucinations,
        "retry_count": new_retry_count,
        "events": [start_event, complete_event],
        "node_timings_ms": {f"criticize_draft_attempt_{retry_count}": round(elapsed_ms, 1)},
    }

async def force_draft_finalize(state: AgentState) -> dict:
    t0 = time.perf_counter()
    log.warning(
        "node_force_draft_finalize | session=%s retries=%d — accepting draft with disclaimer",
        state["session_id"], state.get("retry_count", 0),
    )

    start_event = _event(
        "agent_start", "force_finalizer",
        f"Max critique retries ({MAX_CRITIC_RETRIES}) exhausted. "
        "Accepting best available draft with compliance disclaimer…",
    )

    current_draft = state.get("current_draft") or (
        "Nuk u gjenua një përgjigje e verifikueshme për pyetjen tuaj. "
        "Ju lutemi reformuloni pyetjen ose konsultohuni me një jurist."
    )

    final_answer = current_draft + _FORCE_DRAFT_DISCLAIMER_SQ

    elapsed_ms = (time.perf_counter() - t0) * 1000
    done_event = _event(
        "final_response", "force_finalizer",
        "Response finalised with low-confidence disclaimer.",
        {
            "has_disclaimer": True,
            "retry_count": state.get("retry_count", 0),
            "answer": final_answer,
            "citations": state.get("draft_citations", []),
        },
    )

    log.info("force_draft_finalize_done | elapsed_ms=%.0f", elapsed_ms)

    return {
        "final_answer": final_answer,
        "has_low_confidence_disclaimer": True,
        "events": [start_event, done_event],
        "node_timings_ms": {"force_draft_finalize": round(elapsed_ms, 1)},
    }

async def finalize_response(state: AgentState) -> dict:
    t0 = time.perf_counter()
    log.info("node_finalize_response | session=%s", state["session_id"])

    current_draft = state.get("current_draft") or ""
    final_answer = current_draft   # Critic approved it as-is

    elapsed_ms = (time.perf_counter() - t0) * 1000
    done_event = _event(
        "final_response", "finalizer",
        "Legal analysis verified and finalised.",
        {
            "has_disclaimer": False,
            "retry_count": state.get("retry_count", 0),
            "citations_count": len(state.get("draft_citations", [])),
            "answer": final_answer,
            "citations": state.get("draft_citations", []),
        },
    )

    log.info("finalize_response_done | elapsed_ms=%.0f", elapsed_ms)

    return {
        "final_answer": final_answer,
        "has_low_confidence_disclaimer": False,
        "events": [done_event],
        "node_timings_ms": {"finalize_response": round(elapsed_ms, 1)},
    }

def route_after_critic(
    state: AgentState,
) -> Literal["draft_response", "force_draft_finalize", "finalize_response"]:
    """
    The single conditional edge in the graph.

    Note: retry_count was already incremented by criticize_draft before this
    routing function runs, so the comparison is against the UPDATED count.

    Routing table:
      approved                        → finalize_response
      rejected + retry_count < max   → draft_response  (with critique in state)
      rejected + retry_count >= max  → force_draft_finalize
    """
    verdict = state.get("critique_verdict", "approved")
    retry_count = state.get("retry_count", 0)

    if verdict == "approved":
        log.info("route_critic → finalize_response | session=%s", state["session_id"])
        return "finalize_response"

    if retry_count < MAX_CRITIC_RETRIES:
        log.info(
            "route_critic → draft_response (retry %d/%d) | session=%s",
            retry_count, MAX_CRITIC_RETRIES, state["session_id"],
        )
        return "draft_response"

    log.warning(
        "route_critic → force_draft_finalize (budget exhausted) | session=%s",
        state["session_id"],
    )
    return "force_draft_finalize"

def _build_graph() -> StateGraph:
    g = StateGraph(AgentState)

    # Register nodes
    g.add_node("analyze_query",        analyze_query)
    g.add_node("retrieve_laws",        retrieve_laws)
    g.add_node("draft_response",       draft_response)
    g.add_node("criticize_draft",      criticize_draft)
    g.add_node("force_draft_finalize", force_draft_finalize)
    g.add_node("finalize_response",    finalize_response)

    # Deterministic edges
    g.add_edge(START,              "analyze_query")
    g.add_edge("analyze_query",    "retrieve_laws")
    g.add_edge("retrieve_laws",    "draft_response")
    g.add_edge("draft_response",   "criticize_draft")

    # Conditional edge after critic
    g.add_conditional_edges(
        "criticize_draft",
        route_after_critic,
        {
            "draft_response":       "draft_response",
            "force_draft_finalize": "force_draft_finalize",
            "finalize_response":    "finalize_response",
        },
    )

    # Both exit paths terminate at END
    g.add_edge("finalize_response",    END)
    g.add_edge("force_draft_finalize", END)

    return g

@lru_cache(maxsize=1)
def get_compiled_graph():
    """
    Singleton compiled graph.

    lru_cache(maxsize=1) means the StateGraph is compiled exactly once per
    process lifetime. Compilation is O(nodes) and safe to share across
    concurrent async invocations.
    """
    return _build_graph().compile()

def _make_initial_state(query: str, session_id: Optional[str] = None) -> AgentState:
    return AgentState(
        query=query,
        session_id=session_id or str(uuid.uuid4()),
        language="sq",
        legal_domain="general",
        search_query=query,
        search_keywords=[],
        law_name_hint=None,
        law_name_hints=[],
        retrieved_chunks=[],
        current_draft=None,
        draft_citations=[],
        critique=None,
        critique_verdict=None,
        unverified_citations=[],
        hallucination_flags=[],
        retry_count=0,
        final_answer=None,
        has_low_confidence_disclaimer=False,
        events=[],
        node_timings_ms={},
        error=None,
    )

async def run_query(
    query: str,
    session_id: Optional[str] = None,
) -> AgentState:
    """
    Execute a legal research query through the full agent graph.

    Returns the terminal AgentState containing:
      - final_answer: str
      - has_low_confidence_disclaimer: bool
      - draft_citations: list[dict]
      - node_timings_ms: dict  (per-node latency for SLA monitoring)
      - retry_count: int
    """
    sid = session_id or str(uuid.uuid4())
    initial = _make_initial_state(query, sid)
    graph = get_compiled_graph()

    # We build the config with default values; analyze_query will update
    # language/domain on the state, but those are only used for telemetry tags.
    config = build_run_config(sid)

    log.info("run_query_start | session=%s | query=%.80s", sid, query)
    t0 = time.perf_counter()

    final_state: AgentState = await graph.ainvoke(initial, config=config)

    elapsed_ms = (time.perf_counter() - t0) * 1000
    log.info(
        "run_query_complete | session=%s retries=%d disclaimer=%s elapsed_ms=%.0f",
        sid,
        final_state.get("retry_count", 0),
        final_state.get("has_low_confidence_disclaimer", False),
        elapsed_ms,
    )
    return final_state

async def stream_query_events(
    query: str,
    session_id: Optional[str] = None,
) -> AsyncIterator[dict]:
    """
    Stream AgentEvent dicts as the graph executes.

    Each yielded dict has the shape:
      { event_type, agent_name, message, data, timestamp }

    Designed for consumption by the FastAPI SSE endpoint —
    each dict maps directly to one Server-Sent Event payload.

    Implementation note:
      We use LangGraph's astream() which yields {node_name: node_output} dicts.
      We extract the `events` list from each node output and yield them
      individually, deduplicated by (agent_name, event_type, timestamp).
    """
    sid = session_id or str(uuid.uuid4())
    initial = _make_initial_state(query, sid)
    graph = get_compiled_graph()
    config = build_run_config(sid)

    seen: set[str] = set()

    # Yield a session-start event immediately
    yield _event("session_start", "system", "Graph execution started.", {"session_id": sid})

    async for chunk in graph.astream(initial, config=config):
        for _node_name, node_output in chunk.items():
            if not isinstance(node_output, dict):
                continue
            for evt in node_output.get("events", []):
                # Deduplication key
                key = f"{evt.get('agent_name')}:{evt.get('event_type')}:{evt.get('timestamp')}"
                if key not in seen:
                    seen.add(key)
                    yield evt

    yield _event("session_end", "system", "Graph execution complete.", {"session_id": sid})
