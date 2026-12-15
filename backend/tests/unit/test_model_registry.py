"""Model registry YAML: the packaged file loads, and inconsistent registries fail fast."""

from __future__ import annotations

import copy
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from adpilot.ai.model_router.registry import DEFAULT_REGISTRY, Registry, load_registry

BASE: dict[str, Any] = {
    "models": [
        {
            "id": "openai/small",
            "provider": "openai",
            "capabilities": ["text", "tools", "json_schema"],
            "context_window": 128_000,
            "max_output_tokens": 16_000,
            "price": {
                "input_per_mtok_usd_micros": 150_000,
                "output_per_mtok_usd_micros": 600_000,
                "cached_input_per_mtok_usd_micros": 75_000,
            },
            "regions": ["us", "eu"],
        },
        {
            "id": "google/flash",
            "provider": "google",
            "capabilities": ["text", "vision", "tools", "json_schema"],
            "context_window": 1_000_000,
            "price": {"input_per_mtok_usd_micros": 100_000, "output_per_mtok_usd_micros": 400_000},
            "regions": ["eu"],
        },
    ],
    "aliases": {"fast_cheap": "openai/small", "fast_cheap_alt": "google/flash"},
    "task_classes": {
        "intent_routing": {
            "primary": "fast_cheap",
            "fallback": ["fast_cheap_alt"],
            "timeout_s": 10,
            "max_output_tokens": 1000,
            "requires": ["text", "json_schema"],
        }
    },
}


def _with(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(BASE)
    for dotted, value in changes.items():
        target: Any = data
        *path, last = dotted.split("__")
        for key in path:
            target = target[int(key)] if key.isdigit() else target[key]
        target[last] = value
    return data


def test_packaged_registry_loads_and_routes_the_demo_task() -> None:
    registry = load_registry()
    routes = registry.routes()
    assert routes["demo_brief"].candidates == ("fake/demo-brief",)
    assert routes["demo_brief"].info["fake/demo-brief"].capabilities == {"text", "tools", "json_schema"}
    assert load_registry(DEFAULT_REGISTRY) == registry


def test_routes_resolve_aliases_and_carry_candidate_info(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(BASE))
    route = load_registry(path).routes()["intent_routing"]
    assert route.candidates == ("openai/small", "google/flash")
    assert route.timeout_s == 10 and route.max_output_tokens == 1000 and route.max_retries == 2
    assert route.info["google/flash"].context_window == 1_000_000


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_with(aliases={"fast_cheap": "openai/missing", "fast_cheap_alt": "google/flash"}), "unknown model"),
        (_with(task_classes__intent_routing__primary="nope"), "neither an alias"),
        (_with(models__1__id="openai/small", models__1__provider="openai"), "duplicate model ids"),
        (_with(models__0__provider="google"), "must start with its provider"),
        (_with(models__0__status="shadow"), "shadow model"),
        (_with(models__0__status="deprecated"), "needs sunset_at"),
        (
            _with(models__0__status="deprecated", models__0__sunset_at=str(date.today() - timedelta(days=1))),
            "past its sunset date",
        ),
        (_with(models__0__capabilities=["text"]), "lacks ['json_schema']"),
        (_with(task_classes__intent_routing__max_output_tokens=20_000), "exceeds openai/small"),
        (_with(task_classes__intent_routing__fallback=["fast_cheap"]), "appears twice"),
        (_with(models__0__price__cached_input_per_mtok_usd_micros=999_999), "cached input price"),
        (_with(models__0__price__input_per_mtok_usd_micros=-1), "greater than or equal"),
        (_with(task_classes__intent_routing__timeout_s=0), "greater than 0"),
        (_with(task_classes__intent_routing__tiemout_s=10), "Extra inputs"),  # typo
        (_with(models__0__capabilities=["text", "telepathy"]), "Input should be"),
    ],
)
def test_invalid_registries_fail_fast(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message.replace("[", r"\[").replace("]", r"\]")):
        Registry.model_validate(data)


def test_deprecated_model_with_future_sunset_is_still_routable() -> None:
    later = str(date.today() + timedelta(days=60))
    registry = Registry.model_validate(_with(models__0__status="deprecated", models__0__sunset_at=later))
    assert registry.routes()["intent_routing"].candidates[0] == "openai/small"


def test_worker_settings_point_at_another_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from adpilot.ai.model_router import config
    from adpilot.core import config as core_config

    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(BASE))
    monkeypatch.setenv("ADP_AI_REGISTRY_PATH", str(path))
    core_config.get_settings.cache_clear()
    config.get_router.cache_clear()
    try:
        router = config.get_router()
        assert set(router.routes) == {"intent_routing"}
    finally:
        monkeypatch.delenv("ADP_AI_REGISTRY_PATH")
        core_config.get_settings.cache_clear()
        config.get_router.cache_clear()
