"""Model router (AI_MODEL_ROUTING.md, ADR-0007).

M0 scope: task-class routing over an ordered candidate list, per-call timeout,
fallback on transient/unavailable errors, usage accounting hook. Providers speak
ADK's `LlmRequest`/`LlmResponse` (google-genai types) so ADK agents can use the
router through `RouterLlm` without a translation layer in the agent loop.
Real OpenAI/Gemini providers and credit reservation arrive in M1.

M1 step 1 (ADR-0020): before any call to an *external* provider the router
  * applies the data-classification gate (`gate.refusal_reason`) — a refusal raises
    `ExternalProcessingNotPermitted`, is logged as a security event with an EMF metric, and
    stops the route (no fallback to another candidate);
  * sends a redacted copy of the request (`adpilot.ai.redaction`).
Providers declare `external`; one that does not is treated as external (fail closed).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

import structlog
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse

from adpilot.ai.model_router.gate import DataPolicy, refusal_reason
from adpilot.ai.redaction import SECRET, redact_request
from adpilot.core.config import AiExternalProviders, get_settings

log = structlog.get_logger(__name__)
METRICS_NAMESPACE = "ADPILOT/AI"


class ModelError(Exception):
    transient: bool = False


class TransientModelError(ModelError):
    transient = True


class ModelUnavailable(ModelError):
    """All candidates failed."""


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


class ModelProvider(Protocol):
    name: str
    external: bool  # True for any provider outside this process (OpenAI, Gemini, ...)

    async def generate(self, model: str, request: LlmRequest) -> LlmResponse: ...


@dataclass(frozen=True, slots=True)
class Route:
    task: str
    candidates: tuple[str, ...]  # "provider/model" ids, in preference order
    timeout_s: float = 60.0
    max_output_tokens: int | None = None


@dataclass(slots=True)
class CallRecord:
    task: str
    model_id: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    status: str = "ok"
    fallback_of: str | None = None
    data_classification: str = ""
    redactions: dict[str, int] = field(default_factory=dict)


UsageHook = Callable[[CallRecord], Awaitable[None]]


@dataclass
class ModelRouter:
    providers: dict[str, ModelProvider]
    routes: dict[str, Route]
    on_call: list[UsageHook] = field(default_factory=list)
    # Fail-closed defaults: no external calls, and data of unknown origin counts as customer data.
    external_providers: AiExternalProviders = AiExternalProviders.DISABLED
    data_policy: DataPolicy = field(default_factory=DataPolicy)

    async def generate(self, task: str, request: LlmRequest) -> LlmResponse:
        route = self.routes.get(task)
        if route is None:
            raise ModelUnavailable(f"no route for task {task!r}")
        if route.max_output_tokens is not None:
            request.config.max_output_tokens = route.max_output_tokens
        previous: str | None = None
        last_error: Exception | None = None
        for model_id in route.candidates:
            provider_name, _, model = model_id.partition("/")
            provider = self.providers.get(provider_name)
            if provider is None:
                continue
            record = CallRecord(
                task=task,
                model_id=model_id,
                fallback_of=previous,
                data_classification=self.data_policy.classification.value,
            )
            outgoing = request
            if getattr(provider, "external", True):
                reason = refusal_reason(self.external_providers, self.data_policy)
                if reason is not None:
                    record.status = "refused"
                    await self._emit(record)
                    self._log_refusal(task, model_id, reason)
                    raise ExternalProcessingNotPermitted(
                        reason=reason,
                        model_id=model_id,
                        classification=self.data_policy.classification.value,
                        setting=self.external_providers.value,
                    )
                outgoing, counts = redact_request(request)
                record.redactions = dict(counts)
                if counts[SECRET]:
                    # Count only — the value never reaches a log line.
                    log.warning("security.secret_in_model_input", task=task, model_id=model_id, count=counts[SECRET])
            started = time.monotonic()
            try:
                async with asyncio.timeout(route.timeout_s):
                    response = await provider.generate(model, outgoing)
            except (TimeoutError, TransientModelError) as exc:
                record.status, last_error, previous = "transient_error", exc, model_id
                record.latency_ms = int((time.monotonic() - started) * 1000)
                await self._emit(record)
                continue
            record.latency_ms = int((time.monotonic() - started) * 1000)
            usage = response.usage_metadata
            if usage is not None:
                record.tokens_in = usage.prompt_token_count or 0
                record.tokens_out = usage.candidates_token_count or 0
            await self._emit(record)
            return response
        raise ModelUnavailable(f"all candidates failed for {task!r}") from last_error

    def _log_refusal(self, task: str, model_id: str, reason: str) -> None:
        """Security event; the `_aws` block makes the same JSON log line a CloudWatch EMF metric
        (AiExternalCallsRefused by Environment and Reason) — no PutMetricData permission needed."""
        environment = get_settings().env.value
        log.warning(
            "security.ai_external_call_refused",
            task=task,
            model_id=model_id,
            reason=reason,
            data_classification=self.data_policy.classification.value,
            setting=self.external_providers.value,
            _aws={
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": METRICS_NAMESPACE,
                        "Dimensions": [["Environment", "Reason"]],
                        "Metrics": [{"Name": "AiExternalCallsRefused", "Unit": "Count"}],
                    }
                ],
            },
            Environment=environment,
            Reason=reason,
            AiExternalCallsRefused=1,
        )

    async def _emit(self, record: CallRecord) -> None:
        for hook in self.on_call:
            await hook(record)
