"""Agent catalog.

Every agent definition is listed in `all_agents()`, so worker startup can check that each output
model converts to a strict schema (M1_PLAN.md §7: unsupported constructs fail at startup, not at
the first model call).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from adpilot.ai.model_router.strict_schema import SchemaNotSupported, to_strict

if TYPE_CHECKING:
    from adpilot.ai.runtime_adk.runtime import AgentDefinition


def all_agents() -> tuple[AgentDefinition[Any, Any], ...]:
    from adpilot.ai.agents.demo_brief import DEMO_BRIEF_AGENT  # local import: avoids an import cycle

    return (DEMO_BRIEF_AGENT,)


def check_output_schemas() -> None:
    """Raise `SchemaNotSupported` naming the first agent whose output model strict mode cannot express."""
    for agent in all_agents():
        try:
            to_strict(agent.output_model)
        except SchemaNotSupported as exc:
            raise SchemaNotSupported(f"agent {agent.key} v{agent.version} output model: {exc}") from exc
