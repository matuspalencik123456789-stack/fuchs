"""Data-classification gate (ADR-0020, AI_DATA_HANDLING.md §2).

Pure decision logic; `ModelRouter` applies it before every call to an *external* provider.
Fail closed: a call without a known classification is treated as customer data of an
organization that has not approved external processing.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from adpilot.core.config import AiExternalProviders


class DataClassification(StrEnum):
    SYNTHETIC = "synthetic"  # generated test data (fixtures in the repository)
    CONTROLLED_TEST = "controlled_test"  # test data owned by ADPILOT (e.g. our own marketing site)
    CUSTOMER = "customer"  # anything from an agency, its clients, their sites, documents or accounts


_SENSITIVITY = {
    DataClassification.SYNTHETIC: 0,
    DataClassification.CONTROLLED_TEST: 1,
    DataClassification.CUSTOMER: 2,
}


@dataclass(frozen=True, slots=True)
class DataPolicy:
    """What one agent run's data is, as far as the gate is concerned. Built by the agent runtime
    from the tenant, never from caller input alone. The defaults are the fail-closed case."""

    classification: DataClassification = DataClassification.CUSTOMER
    org_approved: bool = False

    @classmethod
    def for_tenant(
        cls,
        *,
        is_test_fixture: bool,
        external_processing_approved: bool,
        requested: DataClassification | None = None,
    ) -> DataPolicy:
        """A test-fixture org's data is `controlled_test`; every other org's is `customer`.
        A caller may raise the classification (`requested`) but never lower it."""
        base = DataClassification.CONTROLLED_TEST if is_test_fixture else DataClassification.CUSTOMER
        if requested is not None and _SENSITIVITY[requested] > _SENSITIVITY[base]:
            base = requested
        return cls(classification=base, org_approved=external_processing_approved)


def refusal_reason(setting: AiExternalProviders, policy: DataPolicy) -> str | None:
    """None if an external provider may receive this data, else a stable reason code."""
    if setting is AiExternalProviders.DISABLED:
        return "external_providers_disabled"
    if policy.classification is DataClassification.CUSTOMER:
        if setting is not AiExternalProviders.CUSTOMER_DATA:
            return "customer_data_not_permitted"
        if not policy.org_approved:
            return "organization_not_approved"
    return None
