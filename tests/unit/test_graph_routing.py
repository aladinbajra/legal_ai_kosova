"""
Unit tests for the LangGraph conditional routing logic in src/agent/graph.py.

Tests cover:
  - route_after_critic()   — the conditional edge after the critic node
  - Retry-count boundary conditions
  - AgentState initialisation completeness

WHY THESE TESTS MATTER
────────────────────────
The retry loop is the backbone of the anti-hallucination system.
A routing bug (e.g. off-by-one on retry_count) can cause:
  • Infinite loops (if the graph never reaches force_draft_finalize)
  • Premature termination (skipping retry cycles the LLM could fix)
Both are silent failures — the graph completes, but the answer quality degrades.
These tests pin the exact routing table so it can never silently regress.
"""
from __future__ import annotations

import pytest

from src.agent.graph import (
    MAX_CRITIC_RETRIES,
    _make_initial_state,
    route_after_critic,
)


# ═══════════════════════════════════════════════════════════════════════════════
# route_after_critic()  — routing table
# ═══════════════════════════════════════════════════════════════════════════════

class TestRouteAfterCritic:
    """
    Routing table (from graph.py docstring):

      approved                          → finalize_response
      rejected + retry_count < MAX      → draft_response   (inject critique)
      rejected + retry_count >= MAX     → force_draft_finalize
    """

    def _state(self, verdict: str, retry_count: int) -> dict:
        """Minimal AgentState stub — only fields the router reads."""
        state = _make_initial_state("test query", "test-session")
        state["critique_verdict"] = verdict
        state["retry_count"] = retry_count
        return state

    # ── Approved paths ────────────────────────────────────────────────────────

    def test_approved_routes_to_finalize(self):
        state = self._state("approved", retry_count=0)
        assert route_after_critic(state) == "finalize_response"

    def test_approved_after_retry_still_finalizes(self):
        state = self._state("approved", retry_count=2)
        assert route_after_critic(state) == "finalize_response"

    def test_approved_at_max_retries_still_finalizes(self):
        state = self._state("approved", retry_count=MAX_CRITIC_RETRIES)
        assert route_after_critic(state) == "finalize_response"

    # ── Retry paths ───────────────────────────────────────────────────────────

    def test_rejected_retry_count_0_routes_to_draft(self):
        state = self._state("rejected", retry_count=0)
        assert route_after_critic(state) == "draft_response"

    def test_rejected_retry_count_1_routes_to_draft(self):
        state = self._state("rejected", retry_count=1)
        assert route_after_critic(state) == "draft_response"

    def test_rejected_retry_count_max_minus_1_routes_to_draft(self):
        state = self._state("rejected", retry_count=MAX_CRITIC_RETRIES - 1)
        assert route_after_critic(state) == "draft_response"

    # ── Budget-exhausted paths ────────────────────────────────────────────────

    def test_rejected_at_max_retries_routes_to_force_finalize(self):
        state = self._state("rejected", retry_count=MAX_CRITIC_RETRIES)
        assert route_after_critic(state) == "force_draft_finalize"

    def test_rejected_above_max_retries_routes_to_force_finalize(self):
        state = self._state("rejected", retry_count=MAX_CRITIC_RETRIES + 5)
        assert route_after_critic(state) == "force_draft_finalize"

    # ── Boundary: MAX_CRITIC_RETRIES constant ────────────────────────────────

    def test_max_critic_retries_is_3(self):
        """Pin the constant — changing it without updating tests is a red flag."""
        assert MAX_CRITIC_RETRIES == 3

    def test_retry_boundary_is_exactly_max(self):
        """
        Verify: retry_count=MAX-1 → draft_response (still has budget)
                retry_count=MAX   → force_draft_finalize (budget exhausted)
        """
        assert route_after_critic(self._state("rejected", MAX_CRITIC_RETRIES - 1)) == "draft_response"
        assert route_after_critic(self._state("rejected", MAX_CRITIC_RETRIES)) == "force_draft_finalize"

    # ── Edge cases ────────────────────────────────────────────────────────────

    def test_missing_verdict_routes_to_draft_on_low_retry(self):
        """
        If critique_verdict is None (theoretically unreachable: the critic node
        always sets it to 'approved' on LLM failure), the router treats None as
        not-approved and retries when budget allows.

        This is the correct safe behavior: rather than prematurely finalising,
        we retry. In practice the critic node sets verdict='approved' on any
        internal exception, so this path is never taken in production.
        """
        state = _make_initial_state("test", "sid")
        state["critique_verdict"] = None
        state["retry_count"] = 0
        result = route_after_critic(state)
        # None != "approved" → follows the rejected path with retry budget remaining
        assert result == "draft_response"


# ═══════════════════════════════════════════════════════════════════════════════
# _make_initial_state()  — state completeness
# ═══════════════════════════════════════════════════════════════════════════════

class TestInitialState:
    """
    Ensures _make_initial_state() produces a complete, valid AgentState.
    Missing fields cause KeyError in LangGraph nodes — they must all be present.
    """

    REQUIRED_FIELDS = [
        "query", "session_id", "language", "legal_domain",
        "search_query", "search_keywords", "law_name_hint", "law_name_hints",
        "retrieved_chunks", "current_draft", "draft_citations",
        "critique", "critique_verdict", "unverified_citations",
        "hallucination_flags", "retry_count", "final_answer",
        "has_low_confidence_disclaimer", "events", "node_timings_ms", "error",
    ]

    def test_all_required_fields_present(self):
        state = _make_initial_state("test query")
        for field in self.REQUIRED_FIELDS:
            assert field in state, f"Missing required field: {field!r}"

    def test_defaults_are_correct_types(self):
        state = _make_initial_state("test query", "my-session-id")
        assert state["query"] == "test query"
        assert state["session_id"] == "my-session-id"
        assert state["retry_count"] == 0
        assert state["language"] == "sq"
        assert state["retrieved_chunks"] == []
        assert state["draft_citations"] == []
        assert state["events"] == []
        assert state["node_timings_ms"] == {}
        assert state["has_low_confidence_disclaimer"] is False
        assert state["final_answer"] is None
        assert state["error"] is None

    def test_auto_generates_session_id(self):
        state = _make_initial_state("test")
        assert state["session_id"] != ""
        assert len(state["session_id"]) == 36  # UUID4 format

    def test_two_states_have_different_session_ids(self):
        s1 = _make_initial_state("q1")
        s2 = _make_initial_state("q2")
        assert s1["session_id"] != s2["session_id"]
