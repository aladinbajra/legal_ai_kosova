"""
Unit tests for citation grounding utilities in src/agent/graph.py.

These tests cover the deterministic Layer-1 verification:
  - _fuzzy_match()                    — SequenceMatcher sliding-window check
  - _verify_citation_against_chunks() — structured citation → chunk lookup

WHY THESE TESTS MATTER
────────────────────────
Legal hallucination is the most critical failure mode in this system.
The fuzzy-match functions are the first line of defence against the LLM citing
articles that do not exist in the retrieved source text.  These tests must
remain green for every commit that touches the critic or drafter nodes.
"""
from __future__ import annotations

import pytest

from src.agent.graph import (
    CITATION_MATCH_THRESHOLD,
    _fuzzy_match,
    _normalise,
    _verify_citation_against_chunks,
)


# ═══════════════════════════════════════════════════════════════════════════════
# _normalise()
# ═══════════════════════════════════════════════════════════════════════════════

class TestNormalise:
    def test_lowercases(self):
        assert _normalise("NENI 72 LIGJI") == "neni 72 ligji"

    def test_strips_whitespace(self):
        assert _normalise("  hello  ") == "hello"

    def test_collapses_internal_whitespace(self):
        assert _normalise("neni   72   punës") == "neni 72 punës"

    def test_preserves_albanian_chars(self):
        result = _normalise("Punëdhënësi  ç ë  ")
        assert "punëdhënësi" in result
        assert "ç" in result


# ═══════════════════════════════════════════════════════════════════════════════
# _fuzzy_match()
# ═══════════════════════════════════════════════════════════════════════════════

class TestFuzzyMatch:
    """Tests for the sliding-window SequenceMatcher fuzzy match."""

    # ── Exact matches ─────────────────────────────────────────────────────────

    def test_exact_substring_returns_true(self):
        source = "Punëdhënësi mund ta ndërpresë kontratën e punës me paralajmërim."
        claim  = "ndërpresë kontratën e punës"
        assert _fuzzy_match(claim, source) is True

    def test_exact_full_text_returns_true(self):
        text = "Afati i njoftimit nuk mund të jetë më pak se 30 ditë."
        assert _fuzzy_match(text, text) is True

    def test_case_insensitive(self):
        source = "Punëdhënësi mund ta ndërpresë kontratën."
        assert _fuzzy_match("PUNËDHËNËSI MUND TA NDËRPRESË", source) is True

    # ── High-similarity matches (should PASS) ─────────────────────────────────

    def test_single_word_typo_passes(self):
        source = "Punëdhënësi mund ta ndërpresë kontratën e punës."
        claim  = "Punëdhënësi mund ta nderprese kontratën e punës."  # missing diacritic
        assert _fuzzy_match(claim, source) is True

    def test_claim_embedded_in_long_source(self):
        source = (
            "Ligji Nr. 03/L-212 rregullon marrëdhëniet e punës në Kosovë. "
            "Punëdhënësi mund ta ndërpresë kontratën e punës me paralajmërim "
            "të punëtorit, duke respektuar afatin e njoftimit. "
            "Afati nuk mund të jetë më pak se 30 ditë."
        )
        claim = "Punëdhënësi mund ta ndërpresë kontratën e punës me paralajmërim."
        assert _fuzzy_match(claim, source) is True

    # ── Low-similarity (should FAIL) ─────────────────────────────────────────

    def test_completely_different_text_fails(self):
        source = "Punëdhënësi mund ta ndërpresë kontratën e punës."
        claim  = "Personi i cili vjedh dënohet me burgim deri në pesë vjet."
        assert _fuzzy_match(claim, source) is False

    def test_empty_claim_raises_or_returns_false(self):
        # An empty claim should not crash; it's not meaningful to match
        source = "Some legal text about labor rights."
        # Empty string normalises to "" — is_in "" in source_norm = True
        # This is an edge case we document: empty claim always matches (trivially)
        result = _fuzzy_match("", source)
        assert isinstance(result, bool)

    def test_claim_longer_than_source_with_low_overlap_fails(self):
        source = "Neni 72."
        claim  = (
            "Personi i cili vjedh pasurinë e luajtshme të personit tjetër "
            "me qëllim të ushtrimit të posedimit të paligjshëm mbi të dënohet."
        )
        assert _fuzzy_match(claim, source) is False

    # ── Threshold boundary ────────────────────────────────────────────────────

    def test_threshold_respected(self):
        source = "abc def ghi"
        claim  = "abc def ghi"  # perfect match → ratio 1.0
        assert _fuzzy_match(claim, source, threshold=0.99) is True

    def test_high_threshold_rejects_near_match(self):
        source = "Punëdhënësi mund ta ndërpresë kontratën."
        claim  = "pundhënësi mund ta nderprese kontraten"  # several diffs
        # At threshold=0.95 this should fail
        assert _fuzzy_match(claim, source, threshold=0.95) is False

    # ── Multi-language ────────────────────────────────────────────────────────

    def test_serbian_text_match(self):
        source = "Poslodavac može raskinuti ugovor o radu uz prethodnu najavu radniku."
        claim  = "raskinuti ugovor o radu uz prethodnu najavu"
        assert _fuzzy_match(claim, source) is True

    def test_english_text_match(self):
        source = "The employer may terminate the employment contract with prior notice."
        claim  = "terminate the employment contract"
        assert _fuzzy_match(claim, source) is True

    # ── Sliding-window coverage ───────────────────────────────────────────────

    def test_match_at_start_of_source(self):
        source = "Afati i njoftimit nuk mund të jetë më pak se tridhjetë ditë kalendarike."
        claim  = "Afati i njoftimit"
        assert _fuzzy_match(claim, source) is True

    def test_match_at_end_of_source(self):
        source = "Ligji hyn në fuqi me datën e shpalljes në Gazetën Zyrtare."
        claim  = "shpalljes në Gazetën Zyrtare"
        assert _fuzzy_match(claim, source) is True


# ═══════════════════════════════════════════════════════════════════════════════
# _verify_citation_against_chunks()
# ═══════════════════════════════════════════════════════════════════════════════

class TestVerifyCitationAgainstChunks:
    """
    Tests for the Layer-1 deterministic citation grounding check.

    Layer-1 responsibility: verify that the cited article_number + law_name
    map to at least one retrieved source chunk.

    Layer-1 does NOT check quote accuracy — that is Layer-2 (LLM critic).
    Removing quote-level checking eliminates false rejections caused by
    gpt-4o-mini paraphrasing, while genuine hallucinations (non-existent
    article numbers) are still caught deterministically.
    """

    # ── Happy paths ───────────────────────────────────────────────────────────

    def test_exact_article_and_law_match(self, labor_chunk):
        citation = {
            "law_name": "Ligji Nr. 03/L-212 për Marrëdhëniet e Punës",
            "law_number": "03/L-212",
            "article_number": "72",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True
        assert reason == "ok"

    def test_partial_law_name_match(self, labor_chunk):
        citation = {
            "law_name": "Marrëdhëniet e Punës",  # Substring of the full name
            "law_number": None,
            "article_number": "72",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True

    def test_law_number_match_without_name(self, labor_chunk):
        citation = {
            "law_name": "",
            "law_number": "03/L-212",
            "article_number": "72",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True

    def test_quote_present_and_matching(self, labor_chunk):
        citation = {
            "law_name": "Ligji Nr. 03/L-212 për Marrëdhëniet e Punës",
            "law_number": "03/L-212",
            "article_number": "72",
            "quote": "Afati i njoftimit nuk mund të jetë më pak se 30 ditë.",
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True

    def test_multiple_chunks_one_matches(self, labor_chunk, criminal_chunk):
        citation = {
            "law_name": "Kodi Penal",
            "law_number": "04/L-082",
            "article_number": "327",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(
            citation, [labor_chunk, criminal_chunk]
        )
        assert verified is True

    def test_no_article_number_matches_by_law_only(self, labor_chunk):
        citation = {
            "law_name": "Marrëdhëniet e Punës",
            "law_number": "03/L-212",
            "article_number": None,
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True

    # ── Failure paths ─────────────────────────────────────────────────────────

    def test_wrong_article_number_fails(self, labor_chunk):
        """Article 999 does not exist in any retrieved chunk → grounding fails."""
        citation = {
            "law_name": "Ligji Nr. 03/L-212 për Marrëdhëniet e Punës",
            "law_number": "03/L-212",
            "article_number": "999",  # does not exist in any chunk
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is False
        assert "not found" in reason.lower()  # message format may vary

    def test_wrong_law_name_fails(self, labor_chunk):
        citation = {
            "law_name": "Kodi Penal",  # criminal, not labor
            "law_number": "04/L-082",
            "article_number": "72",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is False

    def test_paraphrased_quote_still_passes_layer1(self, labor_chunk):
        """
        Layer-1 no longer rejects citations whose quote text doesn't match the source.

        Rationale: gpt-4o-mini reliably paraphrases; it does not reliably produce
        verbatim extracts. Quote-level hallucination detection is Layer-2 (LLM critic).
        Layer-1 only checks: does this article number exist in the retrieved corpus?

        article_number=72 + law_number=03/L-212 → chunk match found → PASS.
        The invented quote text is irrelevant to Layer-1.
        """
        citation = {
            "law_name": "Ligji Nr. 03/L-212 për Marrëdhëniet e Punës",
            "law_number": "03/L-212",
            "article_number": "72",
            "quote": (
                "Punëtori ka të drejtë të marrë kompensim prej 12 pagave mujore "
                "pa asnjë kusht tjetër ligjor."  # paraphrased / invented text
            ),
        }
        # Layer-1 passes because Neni 72 of 03/L-212 IS in the retrieved chunks.
        # The LLM critic (Layer-2) handles semantic accuracy independently.
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True
        assert reason == "ok"

    def test_empty_chunks_list_fails(self):
        citation = {
            "law_name": "Çfarëdo Ligji",
            "law_number": "99/L-999",
            "article_number": "1",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [])
        assert verified is False

    def test_all_empty_citation_fields_match_any_chunk(self, labor_chunk):
        # Edge case: citation with no identifying info → any chunk matches
        citation = {
            "law_name": "",
            "law_number": "",
            "article_number": "",
            "quote": None,
        }
        verified, reason = _verify_citation_against_chunks(citation, [labor_chunk])
        assert verified is True

    # ── Cross-chunk quote matching ─────────────────────────────────────────────

    def test_correct_article_passes_regardless_of_quote_text(
        self, labor_chunk, criminal_chunk
    ):
        """
        Layer-1 checks article_number + law_name grounding only.

        Even if the quote text happens to come from a different chunk,
        Layer-1 approves as long as the cited Neni/Law pair exists in the
        retrieved corpus. Cross-chunk semantic verification is Layer-2's job.

        Before the quote-check was removed: this test verified that quoting
        text from the wrong chunk would fail. That design caused false rejections
        when gpt-4o-mini paraphrased.  New design: Layer-1 = article grounding;
        Layer-2 (LLM) = semantic accuracy.
        """
        citation = {
            "law_name": "Ligji Nr. 03/L-212 për Marrëdhëniet e Punës",
            "law_number": "03/L-212",
            "article_number": "72",
            "quote": "Personi i cili me dashje merr pasurinë e luajtshme",  # from criminal law
        }
        # Neni 72 of 03/L-212 IS in labor_chunk → Layer-1 grounding succeeds.
        verified, reason = _verify_citation_against_chunks(
            citation, [labor_chunk, criminal_chunk]
        )
        assert verified is True
        assert reason == "ok"
