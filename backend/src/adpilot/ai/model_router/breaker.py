"""Circuit breaker per (provider, model) (AI_MODEL_ROUTING.md §5).

Opens when more than 50 % of at least 20 calls in the last 60 s failed; after 30 s one probe call
is let through (half-open): success closes the circuit, failure re-opens it for another 30 s.
State is per worker process — enough to stop one process hammering a failing model; a shared
(Redis) breaker is not needed at current scale.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True, slots=True)
class BreakerConfig:
    window_s: float = 60.0
    min_calls: int = 20
    failure_ratio: float = 0.5
    open_s: float = 30.0


@dataclass
class CircuitBreaker:
    config: BreakerConfig = field(default_factory=BreakerConfig)
    clock: Callable[[], float] = time.monotonic
    _events: deque[tuple[float, bool]] = field(default_factory=deque)
    _opened_at: float | None = None
    _probe_in_flight: bool = False

    @property
    def state(self) -> BreakerState:
        if self._opened_at is None:
            return BreakerState.CLOSED
        if self.clock() - self._opened_at < self.config.open_s:
            return BreakerState.OPEN
        return BreakerState.HALF_OPEN

    def allow(self) -> bool:
        """May a call go to this model now? In half-open state only one probe at a time."""
        state = self.state
        if state is BreakerState.CLOSED:
            return True
        if state is BreakerState.OPEN or self._probe_in_flight:
            return False
        self._probe_in_flight = True
        return True

    def record(self, ok: bool) -> None:
        now = self.clock()
        if self._opened_at is not None:  # the half-open probe's verdict
            self._probe_in_flight = False
            if ok:
                self._opened_at = None
                self._events.clear()
            else:
                self._opened_at = now
            return
        self._events.append((now, ok))
        while self._events and now - self._events[0][0] > self.config.window_s:
            self._events.popleft()
        total = len(self._events)
        failures = sum(1 for _, good in self._events if not good)
        if total >= self.config.min_calls and failures / total > self.config.failure_ratio:
            self._opened_at = now
            self._events.clear()

    def release(self) -> None:
        """A call ended without a health verdict (e.g. cancelled): free the probe slot."""
        self._probe_in_flight = False


@dataclass
class BreakerRegistry:
    config: BreakerConfig = field(default_factory=BreakerConfig)
    clock: Callable[[], float] = time.monotonic
    _breakers: dict[str, CircuitBreaker] = field(default_factory=dict)

    def get(self, model_id: str) -> CircuitBreaker:
        breaker = self._breakers.get(model_id)
        if breaker is None:
            breaker = self._breakers[model_id] = CircuitBreaker(self.config, self.clock)
        return breaker
