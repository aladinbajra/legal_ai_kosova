"""Quick sanity check for graph.py after refactoring."""
import sys
sys.path.insert(0, ".")

from src.agent.graph import (
    _fuzzy_match, _normalise, _verify_citation_against_chunks,
    route_after_critic, _make_initial_state,
    MAX_CRITIC_RETRIES, CITATION_MATCH_THRESHOLD,
    get_compiled_graph,
    _DRAFT_RESPONSE_PROMPT, _CRITICIZE_DRAFT_PROMPT,
)

errors = []

# 1. No double-brace bug
if "{{" in _DRAFT_RESPONSE_PROMPT:
    errors.append("DOUBLE BRACE {{ in DRAFT prompt")
if "{{" in _CRITICIZE_DRAFT_PROMPT:
    errors.append("DOUBLE BRACE {{ in CRITIC prompt")

# 2. critique_section placeholder still present + replaceable
replaced = _DRAFT_RESPONSE_PROMPT.replace("{critique_section}", "TEST")
if "TEST" not in replaced:
    errors.append("critique_section replace broken")
if "{critique_section}" in replaced:
    errors.append("critique_section not replaced")

# 3. JSON keys present in prompts
for key in ["answer_text", "citations", "confidence", "law_name", "article_number"]:
    if key not in _DRAFT_RESPONSE_PROMPT:
        errors.append(f"Missing key '{key}' in draft prompt")

for key in ["verdict", "unverified_citations", "hallucination_flags", "improvement_instructions"]:
    if key not in _CRITICIZE_DRAFT_PROMPT:
        errors.append(f"Missing key '{key}' in critic prompt")

# 4. No 'quote' field in draft prompt schema
if '"quote"' in _DRAFT_RESPONSE_PROMPT:
    errors.append("'quote' field still in draft prompt schema — should be removed")

# 5. Graph compiles
try:
    g = get_compiled_graph()
    print(f"Graph compiled OK  ({type(g).__name__})")
except Exception as e:
    errors.append(f"Graph compile failed: {e}")

# 6. Constants
print(f"MAX_CRITIC_RETRIES      = {MAX_CRITIC_RETRIES}")
print(f"CITATION_MATCH_THRESHOLD = {CITATION_MATCH_THRESHOLD}")

if errors:
    print("\nFAILURES:")
    for e in errors:
        print(f"  ✗ {e}")
    sys.exit(1)
else:
    print("\nAll checks PASSED")
