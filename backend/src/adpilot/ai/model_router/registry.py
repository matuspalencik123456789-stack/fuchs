"""Model registry (AI_MODEL_ROUTING.md §3): models, tier aliases and task classes in YAML.

Loaded and validated at worker startup; any inconsistency fails fast instead of at the first
model call. Routing is by tier alias, so swapping a model is a reviewed config change. Concrete
OpenAI / Gemini model ids are chosen in M1 step 8 from eval results; until then the packaged
registry only lists the in-process fake models.

Validation rules:
* unknown keys are errors (typos must not silently fall back to defaults);
* model ids are unique and prefixed with their provider (`<provider>/<model>`);
* aliases point at registered models; task classes point at aliases or model ids;
* a task's candidates are unique, `active` (shadow models only receive shadow traffic) or
  `deprecated` with a sunset date in the future, and have every capability the task requires;
* a task's max_output_tokens fits every candidate; cached-input price ≤ input price.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from adpilot.ai.model_router.budget import Pricing
from adpilot.ai.model_router.router import CandidateInfo, Route

DEFAULT_REGISTRY = Path(__file__).with_name("registry.yaml")


class Capability(StrEnum):
    TEXT = "text"
    VISION = "vision"
    TOOLS = "tools"
    JSON_SCHEMA = "json_schema"
    EMBEDDINGS = "embeddings"
    IMAGE_GENERATION = "image_generation"
    REASONING = "reasoning"  # OpenAI: reasoning items are requested and carried between turns


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Micros = Annotated[int, Field(ge=0)]


class Price(_Strict):
    """USD micros per million tokens (integers: no float money)."""

    input_per_mtok_usd_micros: Micros
    output_per_mtok_usd_micros: Micros
    cached_input_per_mtok_usd_micros: Micros | None = None

    def pricing(self) -> Pricing:
        return Pricing(
            input_per_mtok=self.input_per_mtok_usd_micros,
            output_per_mtok=self.output_per_mtok_usd_micros,
            cached_input_per_mtok=self.cached_input_per_mtok_usd_micros,
        )

    @model_validator(mode="after")
    def _cached_not_dearer(self) -> Self:
        cached = self.cached_input_per_mtok_usd_micros
        if cached is not None and cached > self.input_per_mtok_usd_micros:
            raise ValueError("cached input price cannot exceed the input price")
        return self


class ModelSpec(_Strict):
    id: str = Field(pattern=r"^[a-z0-9_-]+/[A-Za-z0-9._:-]+$")
    provider: str
    capabilities: frozenset[Capability]
    context_window: int = Field(gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    price: Price
    regions: tuple[str, ...] = Field(min_length=1)
    status: Literal["active", "shadow", "deprecated"] = "active"
    sunset_at: date | None = None

    @model_validator(mode="after")
    def _provider_prefix(self) -> Self:
        if self.id.split("/", 1)[0] != self.provider:
            raise ValueError(f"model id {self.id!r} must start with its provider {self.provider!r}/")
        if self.status == "deprecated" and self.sunset_at is None:
            raise ValueError(f"deprecated model {self.id!r} needs sunset_at")
        return self


class TaskClass(_Strict):
    primary: str
    fallback: tuple[str, ...] = ()
    timeout_s: float = Field(gt=0, le=600)
    max_output_tokens: int | None = Field(default=None, gt=0)
    max_retries: int = Field(default=2, ge=0, le=5)
    requires: frozenset[Capability] = frozenset({Capability.TEXT})


class Registry(_Strict):
    models: tuple[ModelSpec, ...]
    aliases: dict[str, str] = Field(default_factory=dict)
    task_classes: dict[str, TaskClass]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [m.id for m in self.models]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate model ids: {sorted({i for i in ids if ids.count(i) > 1})}")
        for alias, target in self.aliases.items():
            if target not in ids:
                raise ValueError(f"alias {alias!r} points at unknown model {target!r}")
        today = date.today()
        for task, tc in self.task_classes.items():
            candidates = self.candidates(task)
            if len(candidates) != len(set(candidates)):
                raise ValueError(f"task {task!r}: a model appears twice in primary/fallback")
            for model_id in candidates:
                spec = self.model(model_id)
                if spec.status == "shadow":
                    raise ValueError(f"task {task!r}: {model_id} is a shadow model (not routable)")
                if spec.status == "deprecated" and spec.sunset_at is not None and spec.sunset_at <= today:
                    raise ValueError(f"task {task!r}: {model_id} is past its sunset date {spec.sunset_at}")
                missing = tc.requires - spec.capabilities
                if missing:
                    raise ValueError(f"task {task!r}: {model_id} lacks {sorted(c.value for c in missing)}")
                limit = spec.max_output_tokens
                if tc.max_output_tokens is not None and limit is not None and tc.max_output_tokens > limit:
                    raise ValueError(f"task {task!r}: max_output_tokens exceeds {model_id}'s limit {limit}")
        return self

    def resolve(self, name: str) -> str:
        model_id = self.aliases.get(name, name)
        if model_id not in {m.id for m in self.models}:
            raise ValueError(f"{name!r} is neither an alias nor a registered model id")
        return model_id

    def model(self, model_id: str) -> ModelSpec:
        for spec in self.models:
            if spec.id == model_id:
                return spec
        raise KeyError(model_id)

    def models_with(self, provider: str, capability: Capability) -> frozenset[str]:
        """Bare model names (without the provider prefix) of `provider` that have `capability`."""
        return frozenset(
            m.id.split("/", 1)[1] for m in self.models if m.provider == provider and capability in m.capabilities
        )

    def candidates(self, task: str) -> tuple[str, ...]:
        tc = self.task_classes[task]
        return tuple(self.resolve(n) for n in (tc.primary, *tc.fallback))

    def routes(self) -> dict[str, Route]:
        routes: dict[str, Route] = {}
        for task, tc in self.task_classes.items():
            candidates = self.candidates(task)
            routes[task] = Route(
                task=task,
                candidates=candidates,
                timeout_s=tc.timeout_s,
                max_output_tokens=tc.max_output_tokens,
                max_retries=tc.max_retries,
                info={
                    c: CandidateInfo(
                        context_window=self.model(c).context_window,
                        capabilities=frozenset(cap.value for cap in self.model(c).capabilities),
                        pricing=self.model(c).price.pricing(),
                        max_output_tokens=self.model(c).max_output_tokens,
                    )
                    for c in candidates
                },
            )
        return routes


def load_registry(path: Path | None = None) -> Registry:
    path = path or DEFAULT_REGISTRY
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return Registry.model_validate(data)
