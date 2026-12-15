"""AWS KMS key provider against an offline KMS emulator (moto). No real AWS is ever contacted:
fake credentials are forced and moto intercepts every call."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber
from moto import mock_aws
from pydantic import ValidationError

from adpilot.core.config import Environment, KmsProvider, Settings
from adpilot.core.security.crypto import (
    KMS_ENCRYPTION_CONTEXT,
    AwsKmsKeyProvider,
    DecryptionError,
    EnvelopeCipher,
    KeyProviderUnavailable,
    build_key_provider,
    credential_aad,
)

REGION = "eu-central-1"


@pytest.fixture
def kms(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for var in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    with mock_aws():
        yield boto3.client("kms", region_name=REGION)


def _key(client: Any) -> str:
    arn: str = client.create_key(Description="adpilot test", KeySpec="SYMMETRIC_DEFAULT")["KeyMetadata"]["Arn"]
    return arn


async def test_seal_and_open_round_trip_through_kms(kms: Any) -> None:
    provider = AwsKmsKeyProvider(_key(kms), kms)
    cipher = EnvelopeCipher(provider)
    aad = credential_aad(uuid.uuid4(), uuid.uuid4(), "google_ads")
    sealed = await cipher.seal(b"refresh-token-value", aad)
    assert sealed.key_id == provider.key_id
    assert b"refresh-token-value" not in sealed.ciphertext + sealed.wrapped_key
    assert await cipher.open(sealed, aad) == b"refresh-token-value"


async def test_data_key_is_bound_to_the_encryption_context(kms: Any) -> None:
    key = _key(kms)
    _, wrapped = await AwsKmsKeyProvider(key, kms).generate_data_key()
    with pytest.raises(kms.exceptions.InvalidCiphertextException):
        kms.decrypt(CiphertextBlob=wrapped, KeyId=key, EncryptionContext={"adpilot:purpose": "other"})
    assert kms.decrypt(CiphertextBlob=wrapped, KeyId=key, EncryptionContext=KMS_ENCRYPTION_CONTEXT)["Plaintext"]


async def test_tampered_wrapped_key_is_a_decryption_error(kms: Any) -> None:
    provider = AwsKmsKeyProvider(_key(kms), kms)
    _, wrapped = await provider.generate_data_key()
    with pytest.raises(DecryptionError):
        await provider.unwrap(wrapped[:-4] + b"XXXX", provider.key_id)


async def test_blob_from_another_key_is_refused(kms: Any) -> None:
    ours, other = AwsKmsKeyProvider(_key(kms), kms), AwsKmsKeyProvider(_key(kms), kms)
    sealed = await EnvelopeCipher(other).seal(b"secret", b"aad")
    with pytest.raises(DecryptionError):  # stored key id is not ours: refused before any KMS call
        await EnvelopeCipher(ours).open(sealed, b"aad")


async def test_aad_still_protects_against_cross_tenant_copy(kms: Any) -> None:
    cipher = EnvelopeCipher(AwsKmsKeyProvider(_key(kms), kms))
    integration = uuid.uuid4()
    sealed = await cipher.seal(b"secret", credential_aad(uuid.uuid4(), integration, "meta"))
    with pytest.raises(DecryptionError):
        await cipher.open(sealed, credential_aad(uuid.uuid4(), integration, "meta"))


async def test_access_denied_is_not_reported_as_bad_ciphertext() -> None:
    # The API role may not Decrypt (IAM): that must surface as "unavailable", not as tampering.
    client = boto3.client("kms", region_name=REGION, aws_access_key_id="x", aws_secret_access_key="x")
    key = "arn:aws:kms:eu-central-1:123456789012:key/0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    with Stubber(client) as stub:
        stub.add_client_error("decrypt", service_error_code="AccessDeniedException", http_status_code=400)
        with pytest.raises(KeyProviderUnavailable, match="AccessDeniedException"):
            await AwsKmsKeyProvider(key, client).unwrap(b"blob", key)


VALID_KEY = "arn:aws:kms:eu-central-1:123456789012:key/0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


def test_settings_build_an_aws_provider_pinned_to_the_key_arn() -> None:
    settings = Settings(
        env=Environment.STAGING, kms_provider=KmsProvider.AWS, kms_credentials_key_id=VALID_KEY, aws_region=REGION
    )
    provider = build_key_provider(settings)
    assert isinstance(provider, AwsKmsKeyProvider)
    assert provider.key_id == VALID_KEY


@pytest.mark.parametrize(
    "key",
    [
        "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0",  # bare key id: account/region ambiguous
        "alias/adpilot-staging-credentials",  # alias name
        "arn:aws:kms:eu-central-1:123456789012:alias/adpilot-staging-credentials",  # alias can be retargeted
        "arn:aws:kms:eu-central-1:123456789012:key/*",
        "",
    ],
)
def test_only_full_key_arns_are_accepted(key: str) -> None:
    with pytest.raises(ValidationError, match="full KMS key ARN"):
        Settings(env=Environment.STAGING, kms_provider=KmsProvider.AWS, kms_credentials_key_id=key, aws_region=REGION)


@pytest.mark.parametrize("region", [None, "us-east-1"])
def test_region_must_match_the_key(region: str | None) -> None:
    with pytest.raises(ValidationError, match="ADP_AWS_REGION"):
        Settings(
            env=Environment.STAGING, kms_provider=KmsProvider.AWS, kms_credentials_key_id=VALID_KEY, aws_region=region
        )


def test_encryption_context_matches_the_staging_iam_conditions() -> None:
    # The task-role policies require kms:EncryptionContext:adpilot:purpose; if the code's context
    # drifts, staging encryption would fail with AccessDenied. Keep both in lock-step.
    from pathlib import Path

    ecs_tf = (Path(__file__).resolve().parents[3] / "infra/terraform/envs/staging/ecs.tf").read_text()
    [(key, value)] = KMS_ENCRYPTION_CONTEXT.items()
    assert ecs_tf.count(f'"kms:EncryptionContext:{key}"') == 2  # api GenerateDataKey + worker Decrypt
    assert ecs_tf.count(f'["{value}"]') == 2
    assert 'ADP_KMS_PROVIDER           = "aws"' in ecs_tf
