"""Router wiring. M0: deterministic fake provider only (no real model calls in CI)."""

from __future__ import annotations

from functools import lru_cache

from adpilot.ai.model_router.providers.fake import FakeProvider
from adpilot.ai.model_router.router import ModelRouter, Route
from adpilot.core.config import get_settings


@lru_cache
def get_fake_provider() -> FakeProvider:
    from adpilot.ai.agents.demo_brief import register_fake_scripts

    provider = FakeProvider()
    register_fake_scripts(provider)
    return provider


@lru_cache
def get_router() -> ModelRouter:
    return ModelRouter(
        providers={"fake": get_fake_provider()},
        routes={"demo_brief": Route(task="demo_brief", candidates=("fake/demo-brief",), timeout_s=30)},
        external_providers=get_settings().ai_external_providers,
    )
