from __future__ import annotations

import os
import uuid

import pytest

from adpilot.core.security.crypto import DecryptionError, EnvelopeCipher, LocalKeyProvider, credential_aad


@pytest.fixture
def cipher() -> EnvelopeCipher:
    return EnvelopeCipher(LocalKeyProvider(os.urandom(32)))


async def test_roundtrip_and_fresh_data_keys(cipher: EnvelopeCipher) -> None:
    aad = credential_aad(uuid.uuid4(), uuid.uuid4(), "google_ads")
    a = await cipher.seal(b"refresh-token", aad)
    b = await cipher.seal(b"refresh-token", aad)
    assert a.ciphertext != b.ciphertext and a.wrapped_key != b.wrapped_key
    assert await cipher.open(a, aad) == b"refresh-token"


async def test_ciphertext_bound_to_tenant(cipher: EnvelopeCipher) -> None:
    integration = uuid.uuid4()
    sealed = await cipher.seal(b"token", credential_aad(uuid.uuid4(), integration, "meta_ads"))
    with pytest.raises(DecryptionError):
        await cipher.open(sealed, credential_aad(uuid.uuid4(), integration, "meta_ads"))  # other org


async def test_tampering_detected(cipher: EnvelopeCipher) -> None:
    aad = b"x"
    sealed = await cipher.seal(b"secret", aad)
    tampered = type(sealed)(
        sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1]), sealed.wrapped_key, sealed.key_id
    )
    with pytest.raises(DecryptionError):
        await cipher.open(tampered, aad)


async def test_wrong_master_key_cannot_unwrap() -> None:
    sealed = await EnvelopeCipher(LocalKeyProvider(os.urandom(32))).seal(b"s", b"a")
    with pytest.raises(DecryptionError):
        await EnvelopeCipher(LocalKeyProvider(os.urandom(32))).open(sealed, b"a")


def test_local_provider_forbidden_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from adpilot.core.config import get_settings

    monkeypatch.setenv("ADP_ENV", "production")
    monkeypatch.setenv("ADP_KMS_PROVIDER", "local")  # explicit opt-in must still be refused
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError, match="not allowed"):
            get_settings()
    finally:
        monkeypatch.setenv("ADP_ENV", "ci")
        monkeypatch.delenv("ADP_KMS_PROVIDER")
        get_settings.cache_clear()
