"""ADR-0020 data-classification gate: decision matrix and its enforcement in the model router."""

from __future__ import annotations

import itertools

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types
from structlog.testing import capture_logs

from adpilot.ai.model_router.gate import DataClassification, DataPolicy, refusal_reason
from adpilot.ai.model_router.providers.fake import FakeProvider, text_response
from adpilot.ai.model_router.router import (
    CallRecord,
    ExternalProcessingNotPermitted,
    ModelRouter,
    Route,
)
from adpilot.core.config import AiExternalProviders, Settings
from adpilot.workflows.engine.definition import RetryPolicy

C, S = DataClassification, AiExternalProviders


# ---------------------------------------------------------------- decision matrix
@pytest.mark.parametrize(
    ("setting", "classification", "approved", "expected"),
    [
        # disabled: nothing external, whatever the data
        *[(S.DISABLED, c, a, "external_providers_disabled") for c in C for a in (False, True)],
        # test-data-only: test classes yes, customer data never (even if the org is approved)
        *[(S.TEST_DATA_ONLY, c, a, None) for c in (C.SYNTHETIC, C.CONTROLLED_TEST) for a in (False, True)],
        (S.TEST_DATA_ONLY, C.CUSTOMER, False, "customer_data_not_permitted"),
        (S.TEST_DATA_ONLY, C.CUSTOMER, True, "customer_data_not_permitted"),
        # customer-data: customer data only for approved orgs
        *[(S.CUSTOMER_DATA, c, a, None) for c in (C.SYNTHETIC, C.CONTROLLED_TEST) for a in (False, True)],
        (S.CUSTOMER_DATA, C.CUSTOMER, False, "organization_not_approved"),
        (S.CUSTOMER_DATA, C.CUSTOMER, True, None),
    ],
)
def test_refusal_matrix(setting: S, classification: C, approved: bool, expected: str | None) -> None:
    assert refusal_reason(setting, DataPolicy(classification, approved)) == expected


def test_matrix_covers_every_combination() -> None:
    # Guard against a new enum value silently falling through the matrix above.
    assert len(list(itertools.product(S, C, (False, True)))) == 18


def test_policy_defaults_fail_closed() -> None:
    policy = DataPolicy()
    assert policy.classification is C.CUSTOMER and policy.org_approved is False
    assert Settings().ai_external_providers is S.DISABLED


def test_tenant_classification_can_be_raised_but_never_lowered() -> None:
    fixture = DataPolicy.for_tenant(is_test_fixture=True, external_processing_approved=False)
    assert fixture.classification is C.CONTROLLED_TEST
    normal = DataPolicy.for_tenant(is_test_fixture=False, external_processing_approved=True)
    assert normal == DataPolicy(C.CUSTOMER, True)
    for requested in (C.SYNTHETIC, C.CONTROLLED_TEST):
        lowered = DataPolicy.for_tenant(is_test_fixture=False, external_processing_approved=False, requested=requested)
        assert lowered.classification is C.CUSTOMER
    raised = DataPolicy.for_tenant(is_test_fixture=True, external_processing_approved=False, requested=C.CUSTOMER)
    assert raised.classification is C.CUSTOMER


def test_setting_reads_documented_env_values(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw, expected in (("test-data-only", S.TEST_DATA_ONLY), ("customer-data", S.CUSTOMER_DATA)):
        monkeypatch.setenv("ADP_AI_EXTERNAL_PROVIDERS", raw)
        assert Settings().ai_external_providers is expected
    monkeypatch.setenv("ADP_AI_EXTERNAL_PROVIDERS", "yes-please")
    with pytest.raises(ValueError):
        Settings()


# --------------------------------------------------------------- router enforcement
class ExternalFake(FakeProvider):
    external = True


def _request(text: str) -> LlmRequest:
    return LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text=text)])])


def _router(setting: S, policy: DataPolicy, calls: list[CallRecord]) -> tuple[ModelRouter, ExternalFake, FakeProvider]:
    ext, local = ExternalFake(), FakeProvider()
    ext.name = "ext"
    ext.register("m", lambda r: text_response("external"))
    local.register("m", lambda r: text_response("local"))

    async def hook(c: CallRecord) -> None:
        calls.append(c)

    router = ModelRouter(
        {"ext": ext, "fake": local},
        {"ext_first": Route("ext_first", ("ext/m", "fake/m")), "local": Route("local", ("fake/m",))},
        on_call=[hook],
        external_providers=setting,
        data_policy=policy,
    )
    return router, ext, local


async def test_router_defaults_refuse_external_calls() -> None:
    ext = ExternalFake()
    ext.register("m", lambda r: text_response("external"))
    router = ModelRouter({"fake": ext}, {"t": Route("t", ("fake/m",))})
    with pytest.raises(ExternalProcessingNotPermitted) as exc:
        await router.generate("t", _request("hi"))
    assert exc.value.reason == "external_providers_disabled"
    assert ext.calls == []


async def test_refused_call_never_reaches_provider_and_does_not_fall_back() -> None:
    calls: list[CallRecord] = []
    router, ext, local = _router(S.TEST_DATA_ONLY, DataPolicy(C.CUSTOMER, False), calls)
    with capture_logs() as logs, pytest.raises(ExternalProcessingNotPermitted) as exc:
        await router.generate("ext_first", _request("customer text"))
    assert exc.value.retryable is False
    assert ext.calls == [] and local.calls == []  # the fake fallback candidate is not tried either
    assert [(c.model_id, c.status, c.data_classification) for c in calls] == [("ext/m", "refused", "customer")]
    [event] = [e for e in logs if e["event"] == "security.ai_external_call_refused"]
    assert event["reason"] == "customer_data_not_permitted" and event["log_level"] == "warning"
    assert event["AiExternalCallsRefused"] == 1 and event["Reason"] == "customer_data_not_permitted"
    [metric] = event["_aws"]["CloudWatchMetrics"]
    assert metric["Namespace"] == "ADPILOT/AI"
    assert metric["Metrics"] == [{"Name": "AiExternalCallsRefused", "Unit": "Count"}]
    assert metric["Dimensions"] == [["Environment", "Reason"]] and event["Environment"]


async def test_internal_fake_provider_is_always_allowed() -> None:
    for setting in S:
        calls: list[CallRecord] = []
        router, _, local = _router(setting, DataPolicy(C.CUSTOMER, False), calls)
        response = await router.generate("local", _request("anything"))
        assert response.content.parts[0].text == "local"  # type: ignore[union-attr,index]
        assert local.calls and calls[0].redactions == {}  # internal calls are not rewritten


async def test_provider_without_external_flag_is_treated_as_external() -> None:
    class Bare:
        name = "bare"
        calls: list[LlmRequest] = []

        async def generate(self, model: str, request: LlmRequest) -> object:
            self.calls.append(request)
            return text_response("bare")

    bare = Bare()
    router = ModelRouter({"bare": bare}, {"t": Route("t", ("bare/m",))})  # type: ignore[dict-item]
    with pytest.raises(ExternalProcessingNotPermitted):
        await router.generate("t", _request("hi"))
    assert bare.calls == []


async def test_allowed_external_call_gets_a_redacted_copy() -> None:
    calls: list[CallRecord] = []
    router, ext, _ = _router(S.TEST_DATA_ONLY, DataPolicy(C.CONTROLLED_TEST, False), calls)
    original = _request("Write to jane@shop.example, see https://shop.example/sale?ref=abc, key sk-" + "a" * 24)
    with capture_logs() as logs:
        await router.generate("ext_first", original)
    [(_, sent)] = ext.calls
    sent_text = sent.contents[0].parts[0].text  # type: ignore[index]
    assert sent_text == "Write to [EMAIL], see https://shop.example/sale, key [SECRET]"
    assert original.contents[0].parts[0].text.startswith("Write to jane@")  # type: ignore[index,union-attr]
    assert calls[0].status == "ok" and calls[0].redactions == {"email": 1, "url": 1, "secret": 1}
    [event] = [e for e in logs if e["event"] == "security.secret_in_model_input"]
    assert event["count"] == 1 and "sk-" not in repr(event)


async def test_customer_data_of_approved_org_passes_only_with_customer_data_setting() -> None:
    approved = DataPolicy(C.CUSTOMER, True)
    router, ext, _ = _router(S.CUSTOMER_DATA, approved, [])
    await router.generate("ext_first", _request("ok"))
    assert len(ext.calls) == 1
    router, ext, _ = _router(S.TEST_DATA_ONLY, approved, [])
    with pytest.raises(ExternalProcessingNotPermitted):
        await router.generate("ext_first", _request("ok"))


# --------------------------------------------------------------- workflow retries
def test_non_retryable_errors_are_never_retried() -> None:
    policy = RetryPolicy(max_attempts=3)  # retry_on=(Exception,)
    refused = ExternalProcessingNotPermitted(
        reason="r", model_id="ext/m", classification="customer", setting="disabled"
    )
    assert policy.should_retry(refused, attempt=1) is False
    assert policy.should_retry(RuntimeError("transient"), attempt=1) is True
    assert policy.should_retry(RuntimeError("transient"), attempt=3) is False
