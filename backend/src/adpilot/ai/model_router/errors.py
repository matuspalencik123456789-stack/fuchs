"""Normalised model-call errors (M1_PLAN.md §2, AI_MODEL_ROUTING.md §5).

Providers translate their SDK exceptions into these; the router decides retry, fallback and
circuit-breaker accounting from the class alone:

| Error                          | Same-model retry | Fallback to next candidate          | Breaker  |
|--------------------------------|------------------|-------------------------------------|----------|
| RateLimited(retry_after)       | yes (backoff)    | after retries                       | failure  |
| ProviderTimeout                | yes (backoff)    | after retries                       | failure  |
| ServerError                    | yes (backoff)    | after retries                       | failure  |
| AuthError                      | no               | yes (another provider may work)     | failure  |
| ContextTooLong                 | no               | only to a larger context window     | success* |
| InvalidRequest                 | no               | no (would repeat the failure)       | success* |
| ContentFiltered                | no               | no (would repeat the failure)       | success* |
| ExternalProcessingNotPermitted | no               | no (ADR-0020)                       | —        |

\\* the provider answered, so it is healthy.
"""

from __future__ import annotations


class ModelError(Exception):
    transient: bool = False


class TransientModelError(ModelError):
    """Retryable on the same model (base of RateLimited, ProviderTimeout, ServerError)."""

    transient = True


class RateLimited(TransientModelError):
    def __init__(self, message: str = "rate limited", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ProviderTimeout(TransientModelError):
    pass


class ServerError(TransientModelError):
    pass


class AuthError(ModelError):
    pass


class ContextTooLong(ModelError):
    pass


class InvalidRequest(ModelError):
    pass


class ContentFiltered(ModelError):
    pass


class ModelUnavailable(ModelError):
    """All candidates failed, were skipped or had an open circuit."""


class ModelCallCancelled(ModelError):
    """The run was aborted (ADK abort_signal) while a model call was in flight."""

    retryable = False


class ExternalProcessingNotPermitted(ModelError):
    """The data-classification gate refused an external call (ADR-0020). Never retried, never
    answered by a fallback model: the same data would go to another external provider."""

    retryable = False  # read by the workflow engine's RetryPolicy

    def __init__(self, *, reason: str, model_id: str, classification: str, setting: str) -> None:
        super().__init__(
            f"external model call refused ({reason}): {model_id} for {classification} data "
            f"with ADP_AI_EXTERNAL_PROVIDERS={setting}"
        )
        self.reason = reason
        self.model_id = model_id
        self.classification = classification
