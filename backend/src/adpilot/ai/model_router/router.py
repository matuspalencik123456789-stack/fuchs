"""Model router v2 (AI_MODEL_ROUTING.md §5, ADR-0007, M1_PLAN.md step 2).

Task-class routing over an ordered candidate list. Providers speak ADK's
`LlmRequest`/`LlmResponse` (google-genai types) so ADK agents use the router through
`RouterLlm` without a translation layer in the agent loop. For each candidate, in order:

1. skip it if its provider is not configured, it lacks a capability the request needs
   (tools, json_schema, vision), or — after a ContextTooLong — its context window is not larger;
2. external provider → ADR-0020 data-classification gate (refusal stops the whole route, no
   fallback; security event + EMF metric) and redaction of a copy of the request;
3. circuit breaker per (provider, model): open → skip to the next candidate;
4. call with a per-call timeout, cancelled when the run's abort signal fires;
5. transient errors (RateLimited, ProviderTimeout, ServerError) → up to `max_retries` retries on
   the same model with jittered exponential backoff, honouring Retry-After (a Retry-After longer
   than `Backoff.max_retry_after_s` goes straight to the fallback); then the next candidate.
   AuthError → next candidate. ContextTooLong → only a larger-context candidate.
   InvalidRequest / ContentFiltered → raised, never retried or answered elsewhere.
6. M1 step 3: before each attempt the per-run `RunBudget` is checked, and for a priced model
   the estimated maximum cost (pessimistic input estimate + max output tokens) is reserved
   against the org's monthly limit (`SpendGuard`, atomic in Redis); after the attempt the
   reservation is settled with the actual cost (0 when the provider returned an error).
   A priced model without a tenant or spend guard is refused (fail closed).
Every attempt is reported to the `on_call` hooks (usage ledger, run totals) with its cost.
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

import structlog
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from adpilot.ai.model_router.breaker import BreakerRegistry
from adpilot.ai.model_router.budget import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    Pricing,
    Reservation,
    RunBudget,
    RunBudgetExceeded,
    SpendGuard,
    SpendLimitExceeded,
    estimate_input_tokens,
)
from adpilot.ai.model_router.errors import (
    AuthError,
    ContentFiltered,
    ContextTooLong,
    ExternalProcessingNotPermitted,
    InvalidRequest,
    ModelCallCancelled,
    ModelError,
    ModelUnavailable,
    ProviderTimeout,
    RateLimited,
    ServerError,
    TransientModelError,
)
from adpilot.ai.model_router.gate import DataPolicy, refusal_reason
from adpilot.ai.redaction import SECRET, redact_request
from adpilot.core.config import AiExternalProviders, get_settings

__all__ = [
    "AuthError",
    "Backoff",
    "CallRecord",
    "CandidateInfo",
    "ContentFiltered",
    "ContextTooLong",
    "ExternalProcessingNotPermitted",
    "InvalidRequest",
    "ModelCallCancelled",
    "ModelError",
    "ModelProvider",
    "ModelRouter",
    "ModelUnavailable",
    "ProviderTimeout",
    "RateLimited",
    "Route",
    "RunBudgetExceeded",
    "ServerError",
    "SpendLimitExceeded",
    "TransientModelError",
    "required_capabilities",
]

log = structlog.get_logger(__name__)
METRICS_NAMESPACE = "ADPILOT/AI"


class ModelProvider(Protocol):
    name: str
    external: bool  # True for any provider outside this process (OpenAI, Gemini, ...)

    async def generate(self, model: str, request: LlmRequest) -> LlmResponse: ...


@dataclass(frozen=True, slots=True)
class CandidateInfo:
    """What the registry knows about a candidate. `None` = unknown → not checked."""

    context_window: int | None = None
    capabilities: frozenset[str] | None = None
    pricing: Pricing | None = None  # None = free (in-process fake models)
    max_output_tokens: int | None = None


@dataclass(frozen=True, slots=True, eq=False)
class Route:
    task: str
    candidates: tuple[str, ...]  # "provider/model" ids, in preference order
    timeout_s: float = 60.0
    max_output_tokens: int | None = None
    max_retries: int = 2  # same-model retries for transient errors
    info: Mapping[str, CandidateInfo] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Backoff:
    base_s: float = 0.5
    cap_s: float = 8.0
    max_retry_after_s: float = 20.0  # a longer Retry-After → fall back instead of waiting

    def delay(self, retry_index: int, retry_after: float | None, rng: random.Random) -> float | None:
        """Seconds to wait before retry number `retry_index` (0-based); None = do not wait."""
        if retry_after is not None:
            if retry_after > self.max_retry_after_s:
                return None
            return max(retry_after, 0.0) + rng.uniform(0, self.base_s)  # honour it, de-synchronised
        return rng.uniform(0, min(self.cap_s, self.base_s * 2**retry_index))  # full jitter


@dataclass(slots=True)
class CallRecord:
    task: str
    model_id: str
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    cost_micros_usd: int = 0
    latency_ms: int = 0
    # ok | transient_error | auth_error | context_too_long | invalid_request | content_filtered
    # | refused | circuit_open | cancelled | spend_limit | run_budget
    status: str = "ok"
    fallback_of: str | None = None
    attempt: int = 1
    error_type: str | None = None
    data_classification: str = ""
    redactions: dict[str, int] = field(default_factory=dict)


UsageHook = Callable[[CallRecord], Awaitable[None]]


def required_capabilities(request: LlmRequest) -> frozenset[str]:
    needs = {"text"}
    config = request.config
    if config is not None:
        if config.tools:
            needs.add("tools")
        if config.response_schema is not None or config.response_json_schema is not None:
            needs.add("json_schema")
    for content in request.contents:
        for part in content.parts or []:
            data = part.inline_data or part.file_data
            if data is not None and (data.mime_type or "").startswith("image/"):
                needs.add("vision")
    return frozenset(needs)


def _max_output_tokens(route: Route, info: CandidateInfo) -> int:
    """The output cap a call is reserved for — and therefore also sent to the provider."""
    return route.max_output_tokens or info.max_output_tokens or DEFAULT_MAX_OUTPUT_TOKENS


def _cap_output(request: LlmRequest, cap: int) -> LlmRequest:
    """`request` with `max_output_tokens` ≤ cap. Without this a provider could write more tokens
    than the spend reservation covered (the fake provider ignores the field; real ones bill it)."""
    config = request.config
    if config is not None and config.max_output_tokens is not None and config.max_output_tokens <= cap:
        return request
    config = (config or types.GenerateContentConfig()).model_copy(update={"max_output_tokens": cap})
    return request.model_copy(update={"config": config})


_STATUS = {
    AuthError: "auth_error",
    ContextTooLong: "context_too_long",
    InvalidRequest: "invalid_request",
    ContentFiltered: "content_filtered",
}


@dataclass
class ModelRouter:
    providers: dict[str, ModelProvider]
    routes: dict[str, Route]
    on_call: list[UsageHook] = field(default_factory=list)
    # Fail-closed defaults: no external calls, and data of unknown origin counts as customer data.
    external_providers: AiExternalProviders = AiExternalProviders.DISABLED
    data_policy: DataPolicy = field(default_factory=DataPolicy)
    # Shared by the per-run copies made with dataclasses.replace (same object).
    breakers: BreakerRegistry = field(default_factory=BreakerRegistry)
    backoff: Backoff = field(default_factory=Backoff)
    abort: asyncio.Event | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rng: random.Random = field(default_factory=random.Random)
    # Per-run (set by the agent runtime on its scoped copy).
    tenant: uuid.UUID | None = None
    spend: SpendGuard | None = None
    spend_limit_micros: int = 0
    run_budget: RunBudget | None = None

    async def generate(self, task: str, request: LlmRequest) -> LlmResponse:
        route = self.routes.get(task)
        if route is None:
            raise ModelUnavailable(f"no route for task {task!r}")
        if route.max_output_tokens is not None:
            request.config.max_output_tokens = route.max_output_tokens
        needs = required_capabilities(request)
        previous: str | None = None
        last_error: Exception | None = None
        larger_than: int | None = None  # set after ContextTooLong: only larger windows qualify
        for model_id in route.candidates:
            provider_name, _, model = model_id.partition("/")
            provider = self.providers.get(provider_name)
            info = route.info.get(model_id, CandidateInfo())
            if provider is None:
                continue
            if info.capabilities is not None and not needs <= info.capabilities:
                continue
            if larger_than is not None and (info.context_window is None or info.context_window <= larger_than):
                continue
            outgoing, redactions = await self._prepare(task, model_id, previous, provider, request)
            outgoing = _cap_output(outgoing, _max_output_tokens(route, info))
            breaker = self.breakers.get(model_id)
            if not breaker.allow():
                await self._emit(self._record(task, model_id, previous, status="circuit_open"))
                previous = model_id
                continue
            for attempt in range(1, route.max_retries + 2):
                record = self._record(task, model_id, previous, attempt=attempt, redactions=redactions)
                try:
                    reservation = await self._reserve(route, info, outgoing)
                except (RunBudgetExceeded, SpendLimitExceeded) as exc:
                    breaker.release()
                    record.status = "run_budget" if isinstance(exc, RunBudgetExceeded) else "spend_limit"
                    record.error_type = type(exc).__name__
                    await self._emit(record)
                    raise
                started = time.monotonic()
                try:
                    cost = 0
                    try:
                        response = await self._call(provider, model, outgoing, route.timeout_s)
                        cost = self._cost(info, response)
                    finally:
                        await self._settle(reservation, cost)  # failed calls are not billed: 0
                except TransientModelError as exc:
                    breaker.record(False)
                    await self._failed(record, started, "transient_error", exc)
                    last_error = exc
                    if attempt <= route.max_retries:
                        retry_after = exc.retry_after if isinstance(exc, RateLimited) else None
                        delay = self.backoff.delay(attempt - 1, retry_after, self.rng)
                        if delay is not None:
                            await self.sleep(delay)
                            continue
                    break  # → next candidate
                except AuthError as exc:
                    breaker.record(False)
                    await self._failed(record, started, _STATUS[AuthError], exc)
                    last_error = exc
                    break
                except ContextTooLong as exc:
                    breaker.record(True)
                    await self._failed(record, started, _STATUS[ContextTooLong], exc)
                    if info.context_window is None:
                        raise
                    last_error, larger_than = exc, info.context_window
                    break
                except (InvalidRequest, ContentFiltered) as exc:
                    breaker.record(True)
                    await self._failed(record, started, _STATUS[type(exc)], exc)
                    raise
                except ModelCallCancelled as exc:
                    breaker.release()
                    await self._failed(record, started, "cancelled", exc)
                    raise
                except BaseException:
                    breaker.release()  # unexpected (a bug): no health verdict, but free the probe
                    raise
                breaker.record(True)
                record.latency_ms = int((time.monotonic() - started) * 1000)
                usage = response.usage_metadata
                if usage is not None:
                    record.tokens_in = usage.prompt_token_count or 0
                    record.tokens_out = usage.candidates_token_count or 0
                    record.tokens_cached = usage.cached_content_token_count or 0
                record.cost_micros_usd = cost
                if self.run_budget is not None:
                    self.run_budget.add_tokens(record.tokens_in + record.tokens_out)
                await self._emit(record)
                return response
            previous = model_id
        raise ModelUnavailable(f"all candidates failed or were skipped for {task!r}") from last_error

    # ------------------------------------------------------------------ helpers
    def _record(
        self,
        task: str,
        model_id: str,
        previous: str | None,
        *,
        status: str = "ok",
        attempt: int = 1,
        redactions: dict[str, int] | None = None,
    ) -> CallRecord:
        return CallRecord(
            task=task,
            model_id=model_id,
            fallback_of=previous,
            status=status,
            attempt=attempt,
            data_classification=self.data_policy.classification.value,
            redactions=dict(redactions or {}),
        )

    async def _prepare(
        self, task: str, model_id: str, previous: str | None, provider: ModelProvider, request: LlmRequest
    ) -> tuple[LlmRequest, dict[str, int]]:
        """ADR-0020 gate + redaction for external providers; internal ones get the request as is."""
        if not getattr(provider, "external", True):
            return request, {}
        reason = refusal_reason(self.external_providers, self.data_policy)
        if reason is not None:
            await self._emit(self._record(task, model_id, previous, status="refused"))
            self._log_refusal(task, model_id, reason)
            raise ExternalProcessingNotPermitted(
                reason=reason,
                model_id=model_id,
                classification=self.data_policy.classification.value,
                setting=self.external_providers.value,
            )
        outgoing, counts = redact_request(request)
        if counts[SECRET]:
            # Count only — the value never reaches a log line.
            log.warning("security.secret_in_model_input", task=task, model_id=model_id, count=counts[SECRET])
        return outgoing, dict(counts)

    async def _reserve(self, route: Route, info: CandidateInfo, request: LlmRequest) -> Reservation | None:
        if self.run_budget is not None:
            self.run_budget.before_call()
        if info.pricing is None:
            return None
        estimate = info.pricing.cost_micros(estimate_input_tokens(request), _max_output_tokens(route, info))
        if estimate == 0:
            return None
        if self.spend is None or self.tenant is None:
            raise SpendLimitExceeded("a priced model needs a tenant and a spend guard (none configured)")
        return await self.spend.reserve(self.tenant, estimate, self.spend_limit_micros)

    async def _settle(self, reservation: Reservation | None, cost: int) -> None:
        if reservation is None or self.spend is None:
            return
        try:
            await self.spend.settle(reservation, cost)
        except Exception as exc:  # noqa: BLE001 - a paid answer must not be thrown away
            # The ledger row (Postgres) is still written; nightly reconciliation corrects Redis.
            log.error("ai_spend.settle_failed", reservation=reservation.reservation_id, cost=cost, error=repr(exc))

    @staticmethod
    def _cost(info: CandidateInfo, response: LlmResponse) -> int:
        usage = response.usage_metadata
        if info.pricing is None or usage is None:
            return 0
        return info.pricing.cost_micros(
            usage.prompt_token_count or 0, usage.candidates_token_count or 0, usage.cached_content_token_count or 0
        )

    async def _call(self, provider: ModelProvider, model: str, request: LlmRequest, timeout_s: float) -> LlmResponse:
        if self.abort is not None and self.abort.is_set():
            raise ModelCallCancelled("run aborted before the model call")
        call = asyncio.ensure_future(provider.generate(model, request))
        aborted = asyncio.ensure_future(self.abort.wait()) if self.abort is not None else None
        try:
            async with asyncio.timeout(timeout_s):
                if aborted is None:
                    return await call
                done, _ = await asyncio.wait({call, aborted}, return_when=asyncio.FIRST_COMPLETED)
                if call in done:
                    return call.result()
                raise ModelCallCancelled("run aborted during the model call")
        except TimeoutError as exc:
            raise ProviderTimeout(f"no answer within {timeout_s:g}s") from exc
        finally:
            if not call.done():
                call.cancel()
            if aborted is not None:
                aborted.cancel()

    async def _failed(self, record: CallRecord, started: float, status: str, exc: BaseException) -> None:
        record.status, record.error_type = status, type(exc).__name__
        record.latency_ms = int((time.monotonic() - started) * 1000)
        await self._emit(record)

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
