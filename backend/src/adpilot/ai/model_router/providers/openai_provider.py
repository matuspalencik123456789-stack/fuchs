"""OpenAI provider: Responses API over plain HTTPS (M1_PLAN.md step 5).

`httpx` directly instead of the `openai` SDK (decision 2026-12-15, spike addendum): the
translation already works on JSON dicts, `httpx` is an existing dependency, error mapping by HTTP
status is golden-testable with `httpx.MockTransport`, and the SDK releases every few days. The
router owns retries, backoff, timeouts and fallback, so this class makes exactly one request.

Never logs prompts, answers or error bodies; exception messages carry the HTTP status, the
provider's error code and at most 200 characters of its message.
"""

from __future__ import annotations

import email.utils
import time
from collections.abc import Mapping
from typing import Any

import httpx
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from pydantic import SecretStr

from adpilot.ai.model_router.errors import (
    AuthError,
    ContextTooLong,
    InvalidRequest,
    ModelError,
    ProviderTimeout,
    RateLimited,
    ServerError,
)
from adpilot.ai.model_router.providers.openai_responses import build_request, parse_response

DEFAULT_BASE_URL = "https://api.openai.com/v1"
# The router enforces the per-call timeout; this only bounds a connection the router abandoned.
_HTTP_TIMEOUT = httpx.Timeout(600.0, connect=10.0)
_CONTEXT_PHRASES = ("context length", "context window", "maximum context")


class OpenAIProvider:
    name = "openai"
    external = True  # ADR-0020: every call passes the data-classification gate and redaction

    def __init__(
        self,
        api_key: SecretStr,
        *,
        base_url: str = DEFAULT_BASE_URL,
        reasoning_models: frozenset[str] = frozenset(),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._reasoning_models = reasoning_models
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=_HTTP_TIMEOUT, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def generate(self, model: str, request: LlmRequest) -> LlmResponse:
        body, ctx = build_request(model, request, reasoning=model in self._reasoning_models)
        try:
            response = await self._client.post(
                "/responses",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(f"openai: {type(exc).__name__}") from exc
        except httpx.TransportError as exc:
            raise ServerError(f"openai: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise error_from_http(response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ServerError("openai: response body is not JSON") from exc
        return parse_response(payload, ctx)


def error_from_http(response: httpx.Response) -> ModelError:
    """HTTP error → router error (spike §4)."""
    status = response.status_code
    error: Mapping[str, Any] = {}
    try:
        body = response.json()
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            error = body["error"]
    except ValueError:
        pass
    code = str(error.get("code") or error.get("type") or "")
    message = str(error.get("message") or "")
    text = f"openai HTTP {status} {code}: {message[:200]}".rstrip(": ")
    if status == 429:
        if code == "insufficient_quota":  # billing, not load: waiting does not help
            return AuthError(text)
        return RateLimited(text, retry_after=retry_after_seconds(response.headers))
    if status in (401, 403):
        return AuthError(text)
    if status == 408:
        return ProviderTimeout(text)
    if status == 400 and (
        code == "context_length_exceeded" or any(phrase in message.lower() for phrase in _CONTEXT_PHRASES)
    ):
        return ContextTooLong(text)
    if status >= 500:
        return ServerError(text)
    return InvalidRequest(text)


def retry_after_seconds(headers: Mapping[str, str], now: float | None = None) -> float | None:
    """`retry-after-ms`, then `retry-after` (seconds or an HTTP date); None when absent/invalid."""
    value = headers.get("retry-after-ms")
    if value is not None:
        try:
            return max(float(value) / 1000.0, 0.0)
        except ValueError:
            pass
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(when.timestamp() - (time.time() if now is None else now), 0.0)
