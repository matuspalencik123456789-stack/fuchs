"""Router v2 execution policy (AI_MODEL_ROUTING.md §5) via fault injection on FakeProvider."""

from __future__ import annotations

import asyncio
import random

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from adpilot.ai.model_router.breaker import BreakerConfig, BreakerRegistry
from adpilot.ai.model_router.providers.fake import FakeProvider, text_response
from adpilot.ai.model_router.router import (
    AuthError,
    Backoff,
    CallRecord,
    CandidateInfo,
    ContentFiltered,
    ContextTooLong,
    InvalidRequest,
    ModelCallCancelled,
    ModelRouter,
    ModelUnavailable,
    ProviderTimeout,
    RateLimited,
    Route,
    ServerError,
    required_capabilities,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Env:
    """Two fake providers, recorded calls, a fake sleep and a controllable clock."""

    def __init__(self, route: Route, *, breaker: BreakerConfig | None = None) -> None:
        self.p1, self.p2 = FakeProvider(), FakeProvider()
        self.p1.name, self.p2.name = "p1", "p2"
        self.p1.register("m", lambda r: text_response("primary"))
        self.p2.register("m", lambda r: text_response("secondary"))
        self.p2.register("big", lambda r: text_response("long context"))
        self.calls: list[CallRecord] = []
        self.sleeps: list[float] = []
        self.clock = Clock()

        async def hook(c: CallRecord) -> None:
            self.calls.append(c)

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock.now += seconds

        self.router = ModelRouter(
            {"p1": self.p1, "p2": self.p2},
            {route.task: route},
            on_call=[hook],
            breakers=BreakerRegistry(breaker or BreakerConfig(), clock=self.clock),
            sleep=sleep,
            rng=random.Random(7),
        )

    async def run(self, task: str = "t") -> str:
        response = await self.router.generate(task, LlmRequest())
        return response.content.parts[0].text  # type: ignore[union-attr,index,return-value]

    def trace(self) -> list[tuple[str, str, int]]:
        return [(c.model_id, c.status, c.attempt) for c in self.calls]


ROUTE = Route("t", ("p1/m", "p2/m"), max_retries=2)


# ------------------------------------------------------------------ happy path
async def test_primary_used_and_usage_recorded() -> None:
    env = Env(ROUTE)
    assert await env.run() == "primary"
    assert env.trace() == [("p1/m", "ok", 1)]
    assert env.calls[0].tokens_in == 10 and env.calls[0].tokens_out == 10


async def test_unknown_task_and_all_failing() -> None:
    env = Env(ROUTE)
    with pytest.raises(ModelUnavailable):
        await env.router.generate("nope", LlmRequest())
    env.p1.failures["m"] = env.p2.failures["m"] = 10
    with pytest.raises(ModelUnavailable) as exc:
        await env.run()
    assert isinstance(exc.value.__cause__, ServerError)
    assert [c.status for c in env.calls] == ["transient_error"] * 6  # 3 attempts on each model


# ----------------------------------------------------------------------- retries
async def test_transient_error_retried_on_same_model_then_succeeds() -> None:
    env = Env(ROUTE)
    env.p1.faults["m"] = [ServerError("502"), ProviderTimeout("slow")]
    assert await env.run() == "primary"
    assert env.trace() == [("p1/m", "transient_error", 1), ("p1/m", "transient_error", 2), ("p1/m", "ok", 3)]
    assert len(env.sleeps) == 2
    assert 0 <= env.sleeps[0] <= 0.5 and 0 <= env.sleeps[1] <= 1.0  # full jitter, doubling cap


async def test_retries_exhausted_falls_back_to_next_candidate() -> None:
    env = Env(ROUTE)
    env.p1.failures["m"] = 3
    assert await env.run() == "secondary"
    assert env.trace() == [
        ("p1/m", "transient_error", 1),
        ("p1/m", "transient_error", 2),
        ("p1/m", "transient_error", 3),
        ("p2/m", "ok", 1),
    ]
    assert env.calls[-1].fallback_of == "p1/m"


async def test_429_honours_retry_after() -> None:
    env = Env(ROUTE)
    env.p1.faults["m"] = [RateLimited(retry_after=3.0), RateLimited(retry_after=None)]
    assert await env.run() == "primary"
    assert 3.0 <= env.sleeps[0] <= 3.5  # Retry-After plus at most base_s of jitter
    assert 0 <= env.sleeps[1] <= 1.0  # no Retry-After → plain backoff


async def test_long_retry_after_goes_to_fallback_without_waiting() -> None:
    env = Env(ROUTE)
    env.p1.faults["m"] = [RateLimited(retry_after=120.0)]
    assert await env.run() == "secondary"
    assert env.sleeps == []
    assert env.trace() == [("p1/m", "transient_error", 1), ("p2/m", "ok", 1)]


async def test_timeout_is_transient_and_reported() -> None:
    env = Env(Route("t", ("p1/m", "p2/m"), timeout_s=0.05, max_retries=0))
    env.p1.delays["m"] = 1.0
    assert await env.run() == "secondary"
    assert env.calls[0].status == "transient_error" and env.calls[0].error_type == "ProviderTimeout"


def test_backoff_schedule_is_bounded() -> None:
    backoff, rng = Backoff(base_s=0.5, cap_s=8.0, max_retry_after_s=20), random.Random(1)
    for i in range(10):
        assert 0 <= backoff.delay(i, None, rng) <= min(8.0, 0.5 * 2**i)  # type: ignore[operator]
    assert backoff.delay(0, 21.0, rng) is None
    assert 20.0 <= backoff.delay(0, 20.0, rng) <= 20.5  # type: ignore[operator]


# ------------------------------------------------------------ non-transient errors
@pytest.mark.parametrize("error", [InvalidRequest("bad schema"), ContentFiltered("policy")])
async def test_invalid_request_and_content_filter_never_retry_or_fall_back(error: Exception) -> None:
    env = Env(ROUTE)
    env.p1.faults["m"] = [error]
    with pytest.raises(type(error)):
        await env.run()
    assert len(env.calls) == 1 and env.p2.calls == [] and env.sleeps == []


async def test_auth_error_falls_back_without_retry() -> None:
    env = Env(ROUTE)
    env.p1.faults["m"] = [AuthError("key revoked")]
    assert await env.run() == "secondary"
    assert env.trace() == [("p1/m", "auth_error", 1), ("p2/m", "ok", 1)]


async def test_context_too_long_only_falls_back_to_larger_window() -> None:
    info = {
        "p1/m": CandidateInfo(context_window=32_000),
        "p2/m": CandidateInfo(context_window=32_000),
        "p2/big": CandidateInfo(context_window=1_000_000),
    }
    env = Env(Route("t", ("p1/m", "p2/m", "p2/big"), info=info))
    env.p1.faults["m"] = [ContextTooLong("too long")]
    assert await env.run() == "long context"
    assert env.trace() == [("p1/m", "context_too_long", 1), ("p2/big", "ok", 1)]  # p2/m skipped
    # Without a known window there is nothing to compare against: the error is raised.
    env = Env(ROUTE)
    env.p1.faults["m"] = [ContextTooLong("too long")]
    with pytest.raises(ContextTooLong):
        await env.run()


# -------------------------------------------------------------------- capabilities
async def test_candidates_without_needed_capability_are_skipped() -> None:
    info = {"p1/m": CandidateInfo(capabilities=frozenset({"text"})), "p2/m": CandidateInfo()}
    env = Env(Route("t", ("p1/m", "p2/m"), info=info))
    request = LlmRequest(config=types.GenerateContentConfig(tools=[types.Tool(function_declarations=[])]))
    response = await env.router.generate("t", request)
    assert response.content.parts[0].text == "secondary"  # type: ignore[union-attr,index]
    assert env.p1.calls == []


def test_required_capabilities() -> None:
    assert required_capabilities(LlmRequest()) == {"text"}
    request = LlmRequest(
        contents=[types.Content(role="user", parts=[types.Part.from_bytes(data=b"x", mime_type="image/png")])],
        config=types.GenerateContentConfig(
            tools=[types.Tool(function_declarations=[])], response_schema={"type": "OBJECT"}
        ),
    )
    assert required_capabilities(request) == {"text", "vision", "tools", "json_schema"}


# ----------------------------------------------------------------- circuit breaker
async def test_breaker_open_skips_to_fallback_and_recovers() -> None:
    cfg = BreakerConfig(window_s=60, min_calls=2, failure_ratio=0.5, open_s=30)
    env = Env(Route("t", ("p1/m", "p2/m"), max_retries=0), breaker=cfg)
    env.p1.failures["m"] = 2
    assert await env.run() == "secondary"
    assert await env.run() == "secondary"  # second failure: 2/2 failed → open
    breaker = env.router.breakers.get("p1/m")
    assert breaker.state.value == "open"

    env.calls.clear()
    assert await env.run() == "secondary"
    assert env.trace() == [("p1/m", "circuit_open", 1), ("p2/m", "ok", 1)]
    assert len(env.p1.calls) == 2  # not called while open

    env.clock.now += 31  # half-open: one probe goes through and succeeds → closed
    assert await env.run() == "primary"
    assert breaker.state.value == "closed"


async def test_failed_half_open_probe_reopens() -> None:
    cfg = BreakerConfig(window_s=60, min_calls=1, failure_ratio=0.5, open_s=30)
    env = Env(Route("t", ("p1/m", "p2/m"), max_retries=0), breaker=cfg)
    env.p1.failures["m"] = 2
    await env.run()  # 1/1 failed → open
    env.clock.now += 31
    await env.run()  # probe fails → open again for 30 s
    breaker = env.router.breakers.get("p1/m")
    assert breaker.state.value == "open"
    env.clock.now += 10
    assert breaker.allow() is False


def test_breaker_window_forgets_old_failures() -> None:
    clock = Clock()
    breaker = BreakerRegistry(BreakerConfig(window_s=60, min_calls=4, failure_ratio=0.5), clock=clock).get("x")
    for _ in range(3):
        breaker.record(False)
    clock.now += 61  # those three fall out of the window
    breaker.record(False)
    breaker.record(True)
    breaker.record(True)
    breaker.record(True)
    assert breaker.state.value == "closed"


def test_half_open_allows_a_single_probe_at_a_time() -> None:
    clock = Clock()
    breaker = BreakerRegistry(BreakerConfig(min_calls=1, open_s=30), clock=clock).get("x")
    breaker.record(False)
    clock.now += 31
    assert breaker.allow() is True and breaker.allow() is False
    breaker.release()  # e.g. the probe was cancelled
    assert breaker.allow() is True


# --------------------------------------------------------------------- cancellation
async def test_abort_cancels_in_flight_call() -> None:
    env = Env(Route("t", ("p1/m", "p2/m"), timeout_s=10, max_retries=0))
    env.p1.delays["m"] = 5.0
    abort = asyncio.Event()
    env.router.abort = abort
    task = asyncio.create_task(env.run())
    await asyncio.sleep(0.05)
    abort.set()
    with pytest.raises(ModelCallCancelled):
        await asyncio.wait_for(task, 1.0)
    assert env.trace() == [("p1/m", "cancelled", 1)] and env.p2.calls == []
    with pytest.raises(ModelCallCancelled):  # already aborted: no call at all
        await env.run()
