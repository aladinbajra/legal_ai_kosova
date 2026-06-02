from __future__ import annotations


class LegalAIBaseError(Exception):
    """Base for all domain errors."""
    pass


# --- Ingestion Errors ---
class IngestionError(LegalAIBaseError):
    pass

class ScraperError(IngestionError):
    pass

class DocumentParseError(IngestionError):
    pass

class EmbeddingError(IngestionError):
    pass

class VectorStoreError(IngestionError):
    pass


# --- Agent Errors ---
class AgentError(LegalAIBaseError):
    pass

class RouterError(AgentError):
    pass

class ResearcherError(AgentError):
    pass

class CriticError(AgentError):
    pass

class DrafterError(AgentError):
    pass

class MaxRetriesExceededError(AgentError):
    """Raised when the critic rejects context beyond max retry budget."""
    def __init__(self, retries: int) -> None:
        super().__init__(
            f"Critic rejected retrieved context after {retries} attempts. "
            "Generating best-effort response with disclaimer."
        )
        self.retries = retries


# --- API Errors ---
class APIError(LegalAIBaseError):
    pass

class QueryValidationError(APIError):
    pass
