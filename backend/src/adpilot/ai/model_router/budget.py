"""Usage cost, per-run token budgets and per-org spend reservation (AI_MODEL_ROUTING.md §7).

* Cost is integer USD micros from registry prices (per million tokens), rounded UP per call so
  the ledger never under-reports. No floats anywhere in money paths.
* `RunBudget` caps one agent run (model calls, tokens) — stops runaway tool loops.
* `SpendGuard` reserves an estimated maximum cost per call against the org's monthly limit in
  Redis with one Lua script (atomic check-and-reserve, so parallel calls cannot overspend),
  then settles the reservation with the actual cost. Postgres (`llm_calls`) is the source of
  truth: a cold cache is seeded from it, and the nightly reconciliation job rewrites the cached
  spend from it and drops reservations left behind by crashed workers.
"""

from __future__ import annotations

import math
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from google.adk.models.llm_request import LlmRequest

from adpilot.ai.model_router.errors import ModelError

MTOK = 1_000_000
CHARS_PER_TOKEN_ESTIMATE = 3  # deliberately pessimistic (≈4 for English) → over-reserve, never under
DEFAULT_MAX_OUTPUT_TOKENS = 4096


@dataclass(frozen=True, slots=True)
class Pricing:
    """USD micros per million tokens."""

    input_per_mtok: int
    output_per_mtok: int
    cached_input_per_mtok: int | None = None

    def cost_micros(self, tokens_in: int, tokens_out: int, tokens_cached: int = 0) -> int:
        """`tokens_in` includes cached tokens (as providers report it); those are billed at the
        cached price when the model has one."""
        cached = min(max(tokens_cached, 0), max(tokens_in, 0))
        cached_price = self.input_per_mtok if self.cached_input_per_mtok is None else self.cached_input_per_mtok
        numerator = (
            (tokens_in - cached) * self.input_per_mtok + cached * cached_price + tokens_out * self.output_per_mtok
        )
        return -(-numerator // MTOK)  # ceil division on integers


def estimate_input_tokens(request: LlmRequest) -> int:
    chars = 0
    for content in request.contents:
        for part in content.parts or []:
            if part.text:
                chars += len(part.text)
            if part.function_call is not None:
                chars += len(str(part.function_call.args or {})) + len(part.function_call.name or "")
            if part.function_response is not None:
                chars += len(str(part.function_response.response or {}))
    instruction = request.config.system_instruction if request.config else None
    if isinstance(instruction, str):
        chars += len(instruction)
    if request.config is not None and request.config.tools:
        chars += len(str(request.config.tools))
    return math.ceil(chars / CHARS_PER_TOKEN_ESTIMATE)


# ------------------------------------------------------------------ per-run budget
class RunBudgetExceeded(ModelError):
    """The agent run hit its model-call or token cap. Not retried: the same run would loop again."""

    retryable = False


@dataclass
class RunBudget:
    max_model_calls: int
    max_tokens: int
    calls: int = 0
    tokens: int = 0

    def before_call(self) -> None:
        if self.calls >= self.max_model_calls:
            raise RunBudgetExceeded(f"model call budget exhausted ({self.max_model_calls} calls)")
        if self.tokens >= self.max_tokens:
            raise RunBudgetExceeded(f"token budget exhausted ({self.tokens}/{self.max_tokens} tokens)")
        self.calls += 1

    def add_tokens(self, tokens: int) -> None:
        self.tokens += tokens


# ------------------------------------------------------------------ org spend guard
class SpendLimitExceeded(ModelError):
    """The organization's monthly AI spend limit would be exceeded. Hard stop (BILLING §limits)."""

    retryable = False


@dataclass(frozen=True, slots=True)
class Reservation:
    key: str  # month key prefix
    reservation_id: str
    amount: int


# KEYS[1] = spent (settled micros), KEYS[2] = reserved (outstanding micros), KEYS[3] = reservations hash
# ARGV: limit, amount, reservation id, now (s), ttl (s)
_RESERVE = """
local spent = tonumber(redis.call('GET', KEYS[1]) or '0')
local reserved = tonumber(redis.call('GET', KEYS[2]) or '0')
local limit = tonumber(ARGV[1])
local amount = tonumber(ARGV[2])
if spent + reserved + amount > limit then
  return 0
end
redis.call('INCRBY', KEYS[2], amount)
redis.call('HSET', KEYS[3], ARGV[3], ARGV[2] .. ':' .. ARGV[4])
redis.call('EXPIRE', KEYS[2], ARGV[5])
redis.call('EXPIRE', KEYS[3], ARGV[5])
return 1
"""

# ARGV: reservation id, actual cost, ttl (s). Unknown id (already settled or dropped by
# reconciliation) → only the actual cost is added.
_SETTLE = """
local entry = redis.call('HGET', KEYS[3], ARGV[1])
if entry then
  local amount = tonumber(string.match(entry, '^(%d+)'))
  redis.call('HDEL', KEYS[3], ARGV[1])
  redis.call('DECRBY', KEYS[2], amount)
end
redis.call('INCRBY', KEYS[1], ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""

# ARGV: spent from Postgres, now (s), max reservation age (s), ttl (s). Rewrites the settled
# spend and drops stale reservations; keeps the outstanding total consistent with the hash.
_RECONCILE = """
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[4])
local reserved = 0
local entries = redis.call('HGETALL', KEYS[3])
for i = 1, #entries, 2 do
  local amount, at = string.match(entries[i + 1], '^(%d+):(%d+)$')
  if tonumber(ARGV[2]) - tonumber(at) > tonumber(ARGV[3]) then
    redis.call('HDEL', KEYS[3], entries[i])
  else
    reserved = reserved + tonumber(amount)
  end
end
redis.call('SET', KEYS[2], reserved, 'EX', ARGV[4])
return reserved
"""

SpendLoader = Callable[[uuid.UUID, str], Awaitable[int]]  # (org, "YYYYMM") -> settled micros


def month_key(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y%m")


@dataclass
class SpendGuard:
    """`redis` is a redis.asyncio client; `load_spent` reads the month's settled spend from Postgres."""

    redis: Any
    load_spent: SpendLoader
    ttl_s: int = 40 * 24 * 3600
    stale_after_s: int = 15 * 60
    clock: Callable[[], float] = time.time
    _scripts: dict[str, Any] = field(default_factory=dict)

    def _keys(self, org: uuid.UUID, month: str) -> list[str]:
        base = f"adp:ai_spend:{org}:{month}"
        return [f"{base}:spent", f"{base}:reserved", f"{base}:reservations"]

    def _script(self, name: str, source: str) -> Any:
        if name not in self._scripts:
            self._scripts[name] = self.redis.register_script(source)
        return self._scripts[name]

    async def _seed(self, org: uuid.UUID, month: str, keys: list[str]) -> None:
        if not await self.redis.exists(keys[0]):
            spent = await self.load_spent(org, month)
            await self.redis.set(keys[0], spent, nx=True, ex=self.ttl_s)  # NX: a concurrent seed wins

    async def reserve(self, org: uuid.UUID, amount: int, limit: int, month: str | None = None) -> Reservation:
        month = month or month_key()
        keys = self._keys(org, month)
        await self._seed(org, month, keys)
        reservation = Reservation(key=keys[0].rsplit(":", 1)[0], reservation_id=uuid.uuid4().hex, amount=amount)
        ok = await self._script("reserve", _RESERVE)(
            keys=keys, args=[limit, amount, reservation.reservation_id, int(self.clock()), self.ttl_s]
        )
        if not ok:
            raise SpendLimitExceeded(f"monthly AI spend limit of {limit} USD micros reached for organization {org}")
        return reservation

    async def settle(self, reservation: Reservation, actual: int) -> None:
        keys = [f"{reservation.key}:spent", f"{reservation.key}:reserved", f"{reservation.key}:reservations"]
        await self._script("settle", _SETTLE)(keys=keys, args=[reservation.reservation_id, max(actual, 0), self.ttl_s])

    async def reconcile(self, org: uuid.UUID, month: str, spent: int) -> int:
        """Set the cached spend to Postgres' value, drop stale reservations; returns outstanding."""
        keys = self._keys(org, month)
        return int(
            await self._script("reconcile", _RECONCILE)(
                keys=keys, args=[spent, int(self.clock()), self.stale_after_s, self.ttl_s]
            )
        )

    async def snapshot(self, org: uuid.UUID, month: str) -> tuple[int, int]:
        keys = self._keys(org, month)
        spent, reserved = await self.redis.mget(keys[0], keys[1])
        return int(spent or 0), int(reserved or 0)
