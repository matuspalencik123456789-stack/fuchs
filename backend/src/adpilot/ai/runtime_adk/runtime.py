"""Agent runtime port (AI_AGENT_ARCHITECTURE.md §3, ADR-0006).

`run_agent` executes one ADK agent for one workflow step:
  * ephemeral in-memory ADK session (durable state lives in our tables);
  * read-only tools bound to the tenant context by closure; a before_tool_callback
    enforces the per-agent allow-list and a tool-call budget;
  * structured output validated with Pydantic (one validation, no silent coercion);
  * `agent_runs` row records input, output, models, tokens, status;
  * the router gets the run's data policy (ADR-0020) from the tenant: test-fixture orgs →
    `controlled_test`, every other org → `customer`; a caller can only raise it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeVar

from google.adk.agents import LlmAgent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.function_tool import FunctionTool
from google.genai import types
from pydantic import BaseModel, ValidationError
from sqlalchemy import text, update

from adpilot.ai.model_router.budget import RunBudget
from adpilot.ai.model_router.gate import DataClassification, DataPolicy
from adpilot.ai.model_router.router import CallRecord, ModelCallCancelled, ModelRouter
from adpilot.ai.models import AgentRun
from adpilot.ai.runtime_adk.router_llm import RouterLlm
from adpilot.core.config import get_settings
from adpilot.core.db import get_database
from adpilot.core.ids import new_id
from adpilot.core.tenancy import require_context

InT = TypeVar("InT", bound=BaseModel)
OutT = TypeVar("OutT", bound=BaseModel)


class AgentOutputInvalid(Exception):
    pass


class AgentBudgetExceeded(Exception):
    pass


@dataclass(frozen=True)
class AgentDefinition[InT: BaseModel, OutT: BaseModel]:
    key: str
    version: int
    task: str  # model router task class
    instruction: str
    input_model: type[InT]
    output_model: type[OutT]
    allowed_tools: frozenset[str] = frozenset()
    max_tool_calls: int = 8
    # Per-run TokenBudget (AI_MODEL_ROUTING.md §7): caps runaway loops; counted across retries.
    max_model_calls: int = 16
    max_tokens: int = 200_000


@dataclass
class AgentResult[OutT: BaseModel]:
    output: OutT
    agent_run_id: uuid.UUID
    model_ids: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


async def run_agent[InT: BaseModel, OutT: BaseModel](
    definition: AgentDefinition[InT, OutT],
    agent_input: InT,
    *,
    router: ModelRouter,
    tools: Sequence[Callable[..., Any]] = (),
    workflow_run_id: uuid.UUID | None = None,
    step_id: uuid.UUID | None = None,
    abort_signal: asyncio.Event | None = None,
    data_classification: DataClassification | None = None,
) -> AgentResult[OutT]:
    """`data_classification` can only raise what the tenant implies (e.g. mark data that
    came from a customer even in a test-fixture org); it can never lower it."""
    ctx = require_context()
    run_id = new_id()
    tool_names = {t.__name__ for t in tools}
    if not tool_names <= definition.allowed_tools:
        raise PermissionError(
            f"tools not allowed for {definition.key}: {sorted(tool_names - definition.allowed_tools)}"
        )

    async with get_database().transaction() as session:
        # Raw SQL: the AI runtime must not import domain modules (import-linter contract).
        # RLS shows only the current organization; no row → fail-closed default policy.
        flags = (
            await session.execute(
                text(
                    "SELECT is_test_fixture, ai_external_processing_approved, ai_monthly_spend_limit_micros_usd "
                    "FROM app.organizations WHERE id = :id"
                ),
                {"id": ctx.organization_id},
            )
        ).one_or_none()
        session.add(
            AgentRun(
                id=run_id,
                organization_id=ctx.organization_id,
                workflow_run_id=workflow_run_id,
                step_id=step_id,
                agent_key=definition.key,
                agent_version=definition.version,
                status="running",
                input=agent_input.model_dump(mode="json"),
            )
        )

    calls: list[CallRecord] = []

    async def _collect(record: CallRecord) -> None:
        calls.append(record)
        # One ledger row per attempt, committed immediately: billing evidence survives a crash
        # later in the run (and is what reconciliation trusts).
        provider, _, model = record.model_id.partition("/")
        async with get_database().transaction() as session:
            await session.execute(
                text(
                    "INSERT INTO app.llm_calls (id, organization_id, agent_run_id, workflow_run_id, task, provider,"
                    " model, attempt, status, error_type, fallback_of, data_classification, tokens_in, tokens_out,"
                    " tokens_cached, cost_micros_usd, latency_ms) VALUES (:id, :org, :run, :wf, :task, :provider,"
                    " :model, :attempt, :status, :error_type, :fallback_of, :classification, :tokens_in,"
                    " :tokens_out, :tokens_cached, :cost, :latency)"
                ),
                {
                    "id": new_id(),
                    "org": ctx.organization_id,
                    "run": run_id,
                    "wf": workflow_run_id,
                    "task": record.task,
                    "provider": provider,
                    "model": model,
                    "attempt": record.attempt,
                    "status": record.status,
                    "error_type": record.error_type,
                    "fallback_of": record.fallback_of,
                    "classification": record.data_classification or policy.classification.value,
                    "tokens_in": record.tokens_in,
                    "tokens_out": record.tokens_out,
                    "tokens_cached": record.tokens_cached,
                    "cost": record.cost_micros_usd,
                    "latency": record.latency_ms,
                },
            )

    policy = (
        DataPolicy.for_tenant(
            is_test_fixture=bool(flags.is_test_fixture),
            external_processing_approved=bool(flags.ai_external_processing_approved),
            requested=data_classification,
        )
        if flags is not None
        else DataPolicy()
    )
    limit = flags.ai_monthly_spend_limit_micros_usd if flags is not None else None
    scoped_router = dataclasses.replace(
        router,
        on_call=[*router.on_call, _collect],
        data_policy=policy,
        abort=abort_signal or router.abort,
        tenant=ctx.organization_id,
        spend_limit_micros=get_settings().ai_default_monthly_spend_limit_micros_usd if limit is None else limit,
        run_budget=RunBudget(max_model_calls=definition.max_model_calls, max_tokens=definition.max_tokens),
    )
    tool_calls = 0

    def guard(tool: Any, args: dict[str, Any], tool_context: Any) -> dict[str, Any] | None:
        nonlocal tool_calls
        tool_calls += 1
        if tool.name not in definition.allowed_tools:
            return {"error": f"tool {tool.name} is not allowed"}
        if tool_calls > definition.max_tool_calls:
            return {"error": "tool call budget exhausted; answer with the information you have"}
        return None  # proceed

    agent = LlmAgent(
        name=definition.key,
        model=RouterLlm(model=f"router:{definition.task}", task=definition.task, router=scoped_router),
        instruction=definition.instruction,
        tools=[FunctionTool(t) for t in tools],
        output_schema=definition.output_model,
        before_tool_callback=guard,
    )
    runner = Runner(agent=agent, app_name="adpilot", session_service=InMemorySessionService())
    user_id = str(ctx.actor.user_id or "system")
    adk_session = await runner.session_service.create_session(app_name="adpilot", user_id=user_id)
    message = types.Content(role="user", parts=[types.Part(text=agent_input.model_dump_json())])

    final_text: str | None = None
    status, output_json, errors = "failed", None, None
    try:
        try:
            async for event in runner.run_async(
                user_id=user_id, session_id=adk_session.id, new_message=message, abort_signal=abort_signal
            ):
                if event.is_final_response() and event.content and event.content.parts:
                    texts = [p.text for p in event.content.parts if p.text and not p.thought]
                    if texts:
                        final_text = "".join(texts)
        except ModelCallCancelled as exc:  # the router stopped an in-flight call on abort
            status = "cancelled"
            raise asyncio.CancelledError("agent run aborted") from exc
        if abort_signal is not None and abort_signal.is_set():
            status = "cancelled"
            raise asyncio.CancelledError("agent run aborted")
        if final_text is None:
            raise AgentOutputInvalid("agent produced no final response")
        try:
            output = definition.output_model.model_validate_json(final_text)
        except ValidationError as exc:
            errors = json.loads(exc.json())
            raise AgentOutputInvalid(f"output failed schema validation: {exc.error_count()} errors") from exc
        status, output_json = "succeeded", output.model_dump(mode="json")
        return AgentResult(
            output=output,
            agent_run_id=run_id,
            model_ids=sorted({c.model_id for c in calls if c.status == "ok"}),
            tokens_in=sum(c.tokens_in for c in calls),
            tokens_out=sum(c.tokens_out for c in calls),
        )
    finally:
        async with get_database().transaction() as session:
            await session.execute(
                update(AgentRun)
                .where(AgentRun.id == run_id)
                .values(
                    status=status,
                    output=output_json,
                    validation_errors=errors,
                    model_ids=sorted({c.model_id for c in calls}),
                    tokens_in=sum(c.tokens_in for c in calls),
                    tokens_out=sum(c.tokens_out for c in calls),
                    cost_micros_usd=sum(c.cost_micros_usd for c in calls),
                    finished_at=datetime.now(UTC),
                )
            )
