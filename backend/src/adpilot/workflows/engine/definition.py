"""Workflow definitions (WORKFLOW_ARCHITECTURE.md §2).

A definition is an ordered set of steps. Each step is either:
  * `task`  — an async handler `(StepContext) -> dict` (agent calls are tasks that
              invoke `run_agent`); retried per its RetryPolicy;
  * `wait`  — parks the run until `signal(wait_key, payload)`; payload becomes output.
`next` is a step key, None (end), or a pure function of the step output.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

StepKind = Literal["task", "wait"]


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    backoff_seconds: tuple[int, ...] = (5, 30, 120)
    retry_on: tuple[type[BaseException], ...] = (Exception,)

    def should_retry(self, error: BaseException, attempt: int) -> bool:
        """Errors that declare `retryable = False` (e.g. a refused external model call,
        ADR-0020) are never retried, whatever `retry_on` says."""
        if getattr(error, "retryable", True) is False:
            return False
        return isinstance(error, self.retry_on) and attempt < self.max_attempts

    def delay_for(self, attempt: int) -> int:
        return self.backoff_seconds[min(attempt - 1, len(self.backoff_seconds) - 1)]


@dataclass
class StepContext:
    run_id: uuid.UUID
    step_id: uuid.UUID
    step_key: str
    attempt: int
    organization_id: uuid.UUID
    client_id: uuid.UUID | None
    input: dict[str, Any]
    outputs: dict[str, dict[str, Any]]  # outputs of completed steps
    started_by: uuid.UUID | None
    is_cancelled: Callable[[], Awaitable[bool]]


Handler = Callable[[StepContext], Awaitable[dict[str, Any]]]
NextFn = Callable[[dict[str, Any]], str | None]


@dataclass(frozen=True)
class StepSpec:
    key: str
    kind: StepKind = "task"
    handler: Handler | None = None
    next: str | NextFn | None = None
    queue: str = "default"
    timeout_s: int = 300
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    wait_key: Callable[[StepContext], str] | None = None

    def resolve_next(self, output: dict[str, Any]) -> str | None:
        if callable(self.next):
            return self.next(output)
        return self.next


@dataclass(frozen=True)
class WorkflowDefinition:
    key: str
    version: int
    input_model: type[BaseModel]
    steps: tuple[StepSpec, ...]
    start_permission: str
    subject_type: str | None = None

    def __post_init__(self) -> None:
        keys = [s.key for s in self.steps]
        if len(keys) != len(set(keys)):
            raise ValueError(f"duplicate step keys in {self.key}")
        for s in self.steps:
            if s.kind == "task" and s.handler is None:
                raise ValueError(f"task step {s.key} needs a handler")
            if s.kind == "wait" and s.wait_key is None:
                raise ValueError(f"wait step {s.key} needs a wait_key")
            if isinstance(s.next, str) and s.next not in keys:
                raise ValueError(f"step {s.key} points to unknown step {s.next}")

    @property
    def first(self) -> StepSpec:
        return self.steps[0]

    def step(self, key: str) -> StepSpec:
        for s in self.steps:
            if s.key == key:
                return s
        raise KeyError(key)


_REGISTRY: dict[tuple[str, int], WorkflowDefinition] = {}


def register(definition: WorkflowDefinition) -> WorkflowDefinition:
    _REGISTRY[(definition.key, definition.version)] = definition
    return definition


def get_definition(key: str, version: int | None = None) -> WorkflowDefinition:
    if version is None:
        versions = [v for (k, v) in _REGISTRY if k == key]
        if not versions:
            raise KeyError(key)
        version = max(versions)
    return _REGISTRY[(key, version)]
