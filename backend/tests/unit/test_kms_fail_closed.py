"""Staging/production must never use the local development key (fail closed)."""

from __future__ import annotations

import base64
import os

import pytest
from pydantic import ValidationError

from adpilot.core.config import Environment, KmsProvider, Settings
from adpilot.core.security.crypto import (
    EnvelopeCipher,
    KeyProviderUnavailable,
    LocalKeyProvider,
    UnavailableKeyProvider,
    build_key_provider,
)


@pytest.fixture(autouse=True)
def _no_ambient_kms_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADP_KMS_PROVIDER", raising=False)
    monkeypatch.delenv("ADP_ENV", raising=False)


@pytest.mark.parametrize("env", [Environment.LOCAL, Environment.CI])
def test_local_and_ci_default_to_local_provider(env: Environment) -> None:
    assert Settings(env=env).kms_provider is KmsProvider.LOCAL


@pytest.mark.parametrize("env", [Environment.STAGING, Environment.PRODUCTION])
def test_deployed_environments_default_to_unavailable(env: Environment) -> None:
    assert Settings(env=env).kms_provider is KmsProvider.UNAVAILABLE


@pytest.mark.parametrize("env", [Environment.STAGING, Environment.PRODUCTION])
def test_explicit_local_provider_is_refused_outside_local_and_ci(env: Environment) -> None:
    with pytest.raises(ValidationError, match="local KMS key provider is not allowed"):
        Settings(env=env, kms_provider=KmsProvider.LOCAL)


def test_explicit_local_provider_from_environment_variable_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADP_ENV", "staging")
    monkeypatch.setenv("ADP_KMS_PROVIDER", "local")
    with pytest.raises(ValidationError, match="not allowed"):
        Settings()


def test_aws_provider_without_key_and_region_is_refused() -> None:
    # Still fail closed: "aws" without an explicit key ARN and region never starts.
    with pytest.raises(ValidationError, match="full KMS key ARN"):
        Settings(env=Environment.STAGING, kms_provider=KmsProvider.AWS)


async def test_unavailable_provider_fails_closed_on_seal_and_open() -> None:
    cipher = EnvelopeCipher(build_key_provider(Settings(env=Environment.STAGING)))
    with pytest.raises(KeyProviderUnavailable):
        await cipher.seal(b"refresh-token", b"aad")
    with pytest.raises(KeyProviderUnavailable):
        await UnavailableKeyProvider().unwrap(b"x", "local-master-v1")


def test_local_provider_requires_an_explicit_key() -> None:
    with pytest.raises(KeyProviderUnavailable, match="MASTER_KEY"):
        build_key_provider(Settings(env=Environment.CI, local_kms_master_key_b64=None))
    key = base64.b64encode(os.urandom(32)).decode()
    provider = build_key_provider(Settings(env=Environment.CI, local_kms_master_key_b64=key))
    assert isinstance(provider, LocalKeyProvider)
