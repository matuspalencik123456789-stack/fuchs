"""Router wiring: providers + routes from the validated model registry (registry.yaml).

M1: the in-process fake provider only. Real providers (steps 4–5) are added to `providers`
here; a registry candidate whose provider is not configured is skipped at call time and
reported once at startup.
"""

from __future__ import annotations

from functools import lru_cache

import structlog

from adpilot.ai.model_router.providers.fake import FakeProvider
from adpilot.ai.model_router.registry import load_registry
from adpilot.ai.model_router.router import ModelProvider, ModelRouter
from adpilot.core.config import get_settings

log = structlog.get_logger(__name__)


@lru_cache
def get_fake_provider() -> FakeProvider:
    from adpilot.ai.agents.demo_brief import register_fake_scripts

    provider = FakeProvider()
    register_fake_scripts(provider)
    return provider


@lru_cache
def get_router() -> ModelRouter:
    settings = get_settings()
    registry = load_registry(settings.ai_registry_path)
    providers: dict[str, ModelProvider] = {"fake": get_fake_provider()}
    routes = registry.routes()
    unconfigured = sorted({c.split("/", 1)[0] for r in routes.values() for c in r.candidates} - set(providers))
    if unconfigured:
        log.warning("model_router.providers_not_configured", providers=unconfigured)
    return ModelRouter(providers=providers, routes=routes, external_providers=settings.ai_external_providers)
