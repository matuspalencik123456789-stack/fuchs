"""Application settings (12-factor). Validated at startup; invalid config fails fast."""

from __future__ import annotations

import re
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    CI = "ci"
    STAGING = "staging"
    PRODUCTION = "production"


class KmsProvider(StrEnum):
    LOCAL = "local"  # local AES master key — local development and CI only
    UNAVAILABLE = "unavailable"  # deployed without a real KMS provider: every use fails closed
    AWS = "aws"  # AWS KMS customer-managed key (GenerateDataKey / Decrypt), deployed environments


class AiExternalProviders(StrEnum):
    """Which data may reach an external model provider (ADR-0020, AI_DATA_HANDLING.md §2).
    The fake provider is always allowed; this only gates real providers."""

    DISABLED = "disabled"  # default everywhere: external providers are never called
    TEST_DATA_ONLY = "test-data-only"  # synthetic / controlled test data only (CI evals, local runs)
    CUSTOMER_DATA = "customer-data"  # also customer data of approved orgs — only after Q-08 sign-off


_LOCAL_KMS_ENVIRONMENTS = frozenset({Environment.LOCAL, Environment.CI})
# A full KEY ARN only: a bare key id or alias would resolve in whatever account/region the
# credentials point at, and an alias can be retargeted to another key. Rotation keeps the ARN.
_KMS_KEY_ARN = re.compile(r"arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:key/(mrk-)?[0-9a-f-]{32,36}")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ADP_", env_file=".env", extra="ignore")

    env: Environment = Environment.LOCAL
    service_name: str = "adpilot-backend"
    log_level: str = "INFO"
    log_json: bool = True

    # Runtime DB URL uses the non-owner, RLS-subject role (adpilot_app).
    db_url: SecretStr = SecretStr("postgresql+psycopg://adpilot_app:app@localhost:5432/adpilot")
    # Migrations use the owner role (adpilot_migrator).
    db_migrator_url: SecretStr = SecretStr("postgresql+psycopg://adpilot_migrator:migrator@localhost:5432/adpilot")
    db_pool_size: int = 10
    redis_url: str = "redis://localhost:6379/0"

    # OIDC (resource server side): tokens are validated, never issued here.
    oidc_issuer: str = "http://localhost:8080/realms/adpilot"
    oidc_audience: str = "adpilot-api"
    oidc_jwks_url: str | None = None  # defaults to <issuer>/protocol/openid-connect/certs discovery
    oidc_allowed_algs: list[str] = Field(default_factory=lambda: ["RS256", "ES256"])
    oidc_leeway_seconds: int = 30

    # Envelope encryption. Unset → "local" in local/ci, "unavailable" in staging/production.
    # The local dev key is refused outside local/ci (fail closed, see _check_kms_provider).
    kms_provider: KmsProvider | None = None
    local_kms_master_key_b64: SecretStr | None = None
    # AWS KMS (kms_provider="aws"): the customer-managed key that wraps credential DEKs, as a full
    # key ARN, and its region. Both required — no implicit default key, no guessing.
    kms_credentials_key_id: str | None = None
    aws_region: str | None = None

    # ADR-0020 data-classification gate in the model router. Changing it is a reviewed,
    # per-environment config change; `customer-data` stays off until Q-08 is closed.
    ai_external_providers: AiExternalProviders = AiExternalProviders.DISABLED
    # Model registry YAML (models, tier aliases, task classes); default: the packaged registry.yaml.
    ai_registry_path: Path | None = None
    # Monthly AI spend limit per organization (USD micros) unless the org has its own
    # (organizations.ai_monthly_spend_limit_micros_usd, operator-set). 0 = priced models refused.
    ai_default_monthly_spend_limit_micros_usd: int = Field(default=0, ge=0)
    # OpenAI provider (M1 step 5). Unset key = provider not configured (its candidates are skipped).
    # Calls still need `ai_external_providers` above to allow them (ADR-0020).
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"

    otel_enabled: bool = False
    otel_exporter_endpoint: str = "http://localhost:4318"

    public_web_url: str = "http://localhost:3000"
    membership_cache_seconds: int = 0  # 0 = check membership on every request

    @property
    def is_production(self) -> bool:
        return self.env == Environment.PRODUCTION

    @model_validator(mode="after")
    def _check_kms_provider(self) -> Settings:
        if self.kms_provider is None:
            self.kms_provider = KmsProvider.LOCAL if self.env in _LOCAL_KMS_ENVIRONMENTS else KmsProvider.UNAVAILABLE
        if self.kms_provider is KmsProvider.LOCAL and self.env not in _LOCAL_KMS_ENVIRONMENTS:
            raise ValueError(f"the local KMS key provider is not allowed in environment {self.env.value!r}")
        if self.kms_provider is KmsProvider.AWS:
            key = self.kms_credentials_key_id or ""
            if not _KMS_KEY_ARN.fullmatch(key):
                raise ValueError("kms_provider 'aws' needs ADP_KMS_CREDENTIALS_KEY_ID = a full KMS key ARN")
            if not self.aws_region or self.aws_region != key.split(":")[3]:
                raise ValueError("kms_provider 'aws' needs ADP_AWS_REGION matching the region of the key ARN")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
