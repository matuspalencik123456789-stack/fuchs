"""Router wiring: providers + routes from the validated model registry (registry.yaml).

Providers: the in-process fake provider always; OpenAI (step 5) when `ADP_OPENAI_API_KEY` is set;
Gemini (step 4) is not wired yet. A registry candidate whose provider is not configured is
skipped at call time and reported once at startup.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from functools import lru_cache

import redis.asyncio as aioredis
import structlog
from sqlalchemy import text

from adpilot.ai.model_router.budget import SpendGuard
from adpilot.ai.model_router.providers.fake import FakeProvider
from adpilot.ai.model_router.providers.openai_provider import OpenAIProvider
from adpilot.ai.model_router.registry import Capability, load_registry
from adpilot.ai.model_router.router import ModelProvider, ModelRouter
from adpilot.core.config import get_settings
from adpilot.core.db import get_database

log = structlog.get_logger(__name__)


@lru_cache
def get_fake_provider() -> FakeProvider:
    from adpilot.ai.agents.demo_brief import register_fake_scripts

    provider = FakeProvider()
    register_fake_scripts(provider)
    return provider


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """ "YYYYMM" → [first instant of the month, first instant of the next month) in UTC."""
    start = datetime.strptime(month, "%Y%m").replace(tzinfo=UTC)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start, end


async def load_settled_spend(org: uuid.UUID, month: str) -> int:
    """The org's settled spend for the month from the ledger (source of truth). Runs inside the
    agent run's tenant context, so RLS limits it to that org."""
    start, end = month_bounds(month)
    async with get_database().transaction() as session:
        value = (
            await session.execute(
                text(
                    "SELECT coalesce(sum(cost_micros_usd), 0) FROM app.llm_calls "
                    "WHERE organization_id = :org AND created_at >= :start AND created_at < :end"
                ),
                {"org": org, "start": start, "end": end},
            )
        ).scalar_one()
    return int(value)


@lru_cache
def get_spend_guard() -> SpendGuard:
    # Connections are opened lazily: free (fake) models never touch Redis.
    return SpendGuard(redis=aioredis.from_url(get_settings().redis_url), load_spent=load_settled_spend)


@lru_cache
def get_router() -> ModelRouter:
    settings = get_settings()
    registry = load_registry(settings.ai_registry_path)
    providers: dict[str, ModelProvider] = {"fake": get_fake_provider()}
    if settings.openai_api_key is not None:
        providers["openai"] = OpenAIProvider(
            settings.openai_api_key,
            base_url=settings.openai_base_url,
            reasoning_models=registry.models_with("openai", Capability.REASONING),
        )
    routes = registry.routes()
    unconfigured = sorted({c.split("/", 1)[0] for r in routes.values() for c in r.candidates} - set(providers))
    if unconfigured:
        log.warning("model_router.providers_not_configured", providers=unconfigured)
    return ModelRouter(
        providers=providers,
        routes=routes,
        external_providers=settings.ai_external_providers,
        spend=get_spend_guard(),
    )
