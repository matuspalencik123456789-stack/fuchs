"""M1 step 3: integer-micros cost, per-run budgets, and how the router reserves and settles spend."""

from __future__ import annotations

import uuid
from fractions import Fraction

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types
from hypothesis import given
from hypothesis import strategies as st

from adpilot.ai.model_router.budget import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    Pricing,
    Reservation,
    RunBudget,
    estimate_input_tokens,
)
from adpilot.ai.model_router.providers.fake import FakeProvider, text_response
from adpilot.ai.model_router.router import (
    CallRecord,
    CandidateInfo,
    ModelRouter,
    Route,
    RunBudgetExceeded,
    ServerError,
    SpendLimitExceeded,
)

PRICE = Pricing(input_per_mtok=150_000, output_per_mtok=600_000, cached_input_per_mtok=75_000)


# ------------------------------------------------------------------------ cost
def test_cost_is_exact_integer_micros_rounded_up() -> None:
    # 1,000,000 uncached in + 1,000,000 out = 0.15 + 0.60 USD = 750,000 micros exactly.
    assert PRICE.cost_micros(1_000_000, 1_000_000) == 750_000
    # cached tokens are part of tokens_in and billed at the cached price
    assert PRICE.cost_micros(1_000_000, 0, tokens_cached=400_000) == 600_000 * 150_000 // 1_000_000 + 30_000
    # 1 input token = 0.15 micros → rounded UP to 1 micro (never under-report)
    assert PRICE.cost_micros(1, 0) == 1
    assert PRICE.cost_micros(0, 0) == 0
    # no cached price → cached tokens at the full input price
    assert Pricing(100, 0).cost_micros(1_000_000, 0, tokens_cached=1_000_000) == 100
    # cached count larger than input (bad provider data) is clamped
    assert PRICE.cost_micros(10, 0, tokens_cached=50) == PRICE.cost_micros(10, 0, tokens_cached=10)


@given(
    st.integers(0, 10**9),
    st.integers(0, 10**9),
    st.integers(0, 10**9),
    st.integers(0, 10**7),
    st.integers(0, 10**7),
    st.integers(0, 10**7),
)
def test_property_cost_is_the_exact_value_rounded_up(
    tokens_in: int, tokens_out: int, cached: int, p_in: int, p_out: int, p_cached: int
) -> None:
    price = Pricing(p_in, p_out, min(p_cached, p_in))
    cached = min(cached, tokens_in)
    exact = (
        Fraction(tokens_in - cached, 10**6) * p_in
        + Fraction(cached, 10**6) * min(p_cached, p_in)
        + Fraction(tokens_out, 10**6) * p_out
    )
    cost = price.cost_micros(tokens_in, tokens_out, cached)
    assert isinstance(cost, int) and exact <= cost < exact + 1


def test_input_estimate_is_pessimistic_and_counts_every_part() -> None:
    text = "x" * 3000
    request = LlmRequest(
        contents=[
            types.Content(role="user", parts=[types.Part(text=text)]),
            types.Content(
                role="user",
                parts=[types.Part(function_response=types.FunctionResponse(name="f", response={"a": "b" * 300}))],
            ),
        ],
        config=types.GenerateContentConfig(system_instruction="y" * 300),
    )
    assert estimate_input_tokens(request) >= (3000 + 300 + 300) // 3  # ≥ chars/3 (English ≈ chars/4)


# ------------------------------------------------------------------ run budget
def test_run_budget_caps_calls_and_tokens() -> None:
    budget = RunBudget(max_model_calls=2, max_tokens=100)
    budget.before_call()
    budget.add_tokens(60)
    budget.before_call()
    with pytest.raises(RunBudgetExceeded, match="call budget"):
        budget.before_call()
    budget = RunBudget(max_model_calls=10, max_tokens=100)
    budget.before_call()
    budget.add_tokens(100)
    with pytest.raises(RunBudgetExceeded, match="token budget"):
        budget.before_call()
    assert RunBudgetExceeded("x").retryable is False


# ------------------------------------------------------- router + spend guard stub
class StubGuard:
    def __init__(self, *, refuse: bool = False) -> None:
        self.refuse = refuse
        self.reserved: list[int] = []
        self.settled: list[tuple[int, int]] = []

    async def reserve(self, org: uuid.UUID, amount: int, limit: int, month: str | None = None) -> Reservation:
        if self.refuse or amount > limit:
            raise SpendLimitExceeded("limit")
        self.reserved.append(amount)
        return Reservation(key="k", reservation_id=str(len(self.reserved)), amount=amount)

    async def settle(self, reservation: Reservation, actual: int) -> None:
        self.settled.append((reservation.amount, actual))


def _priced_router(
    guard: StubGuard | None, *, budget: RunBudget | None = None, max_retries: int = 0
) -> tuple[ModelRouter, FakeProvider, list[CallRecord]]:
    provider = FakeProvider()
    provider.register("m", lambda r: text_response("ok", tokens_in=1000, tokens_out=500))
    calls: list[CallRecord] = []

    async def hook(c: CallRecord) -> None:
        calls.append(c)

    info = {"fake/m": CandidateInfo(pricing=PRICE, max_output_tokens=2000)}
    router = ModelRouter(
        {"fake": provider},
        {"t": Route("t", ("fake/m",), max_retries=max_retries, info=info)},
        on_call=[hook],
        tenant=uuid.uuid4(),
        spend=guard,  # type: ignore[arg-type]
        spend_limit_micros=10_000_000,
        run_budget=budget,
    )
    return router, provider, calls


def _request(text: str = "hello") -> LlmRequest:
    return LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text=text)])])


async def test_router_reserves_estimate_and_settles_actual_cost() -> None:
    guard = StubGuard()
    router, _, calls = _priced_router(guard)
    await router.generate("t", _request("hello"))
    estimate = PRICE.cost_micros(estimate_input_tokens(_request("hello")), 2000)  # model's max output
    actual = PRICE.cost_micros(1000, 500)
    assert guard.reserved == [estimate] and guard.settled == [(estimate, actual)]
    assert calls[0].cost_micros_usd == actual == 450  # 0.15 + 0.30 micros-per-token math, exact


async def test_route_max_output_tokens_bounds_the_estimate() -> None:
    guard = StubGuard()
    router, _, _ = _priced_router(guard)
    router.routes["t"] = Route("t", ("fake/m",), max_output_tokens=100, info=router.routes["t"].info)
    await router.generate("t", _request())
    assert guard.reserved == [PRICE.cost_micros(estimate_input_tokens(_request()), 100)]


async def test_failed_attempts_settle_at_zero() -> None:
    guard = StubGuard()
    router, provider, calls = _priced_router(guard, max_retries=1)
    provider.faults["m"] = [ServerError("502")]
    router.sleep = _no_sleep
    await router.generate("t", _request())
    assert [actual for _, actual in guard.settled] == [0, PRICE.cost_micros(1000, 500)]
    assert [c.cost_micros_usd for c in calls] == [0, 450]


async def _no_sleep(_: float) -> None:
    return None


async def test_spend_limit_stops_the_call_before_the_provider() -> None:
    router, provider, calls = _priced_router(StubGuard(refuse=True))
    with pytest.raises(SpendLimitExceeded):
        await router.generate("t", _request())
    assert provider.calls == [] and [c.status for c in calls] == ["spend_limit"]


async def test_priced_model_without_guard_or_tenant_fails_closed() -> None:
    router, provider, calls = _priced_router(None)
    with pytest.raises(SpendLimitExceeded, match="needs a tenant"):
        await router.generate("t", _request())
    assert provider.calls == [] and [c.status for c in calls] == ["spend_limit"]


async def test_free_models_need_no_guard() -> None:
    provider = FakeProvider()
    provider.register("m", lambda r: text_response("ok"))
    router = ModelRouter(
        {"fake": provider}, {"t": Route("t", ("fake/m",), info={"fake/m": CandidateInfo(pricing=Pricing(0, 0))})}
    )
    await router.generate("t", _request())
    assert len(provider.calls) == 1


async def test_run_budget_stops_runaway_loops() -> None:
    budget = RunBudget(max_model_calls=2, max_tokens=10**9)
    router, provider, calls = _priced_router(StubGuard(), budget=budget)
    await router.generate("t", _request())
    await router.generate("t", _request())
    with pytest.raises(RunBudgetExceeded):
        await router.generate("t", _request())
    assert len(provider.calls) == 2 and calls[-1].status == "run_budget"
    assert budget.tokens == 2 * 1500


def test_default_output_cap_used_when_nothing_else_is_known() -> None:
    assert DEFAULT_MAX_OUTPUT_TOKENS == 4096
