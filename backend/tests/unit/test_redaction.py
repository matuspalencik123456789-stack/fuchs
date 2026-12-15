"""Redaction before external model calls (AI_DATA_HANDLING.md §4): examples and properties."""

from __future__ import annotations

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types
from hypothesis import given, settings
from hypothesis import strategies as st

from adpilot.ai.redaction import redact_request, redact_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Mail jane.doe+news@shop.example today", "Mail [EMAIL] today"),
        (
            "See https://user:pw@Shop.example:8443/sale/spring?utm=abc&id=42#top.",
            "See https://shop.example:8443/sale/spring.",
        ),
        ("Profile https://x.example/u/jane@doe.example", "Profile https://x.example/u/[EMAIL]"),
        ("Order page https://shop.example/orders/123456789", "Order page https://shop.example/orders/123456789"),
        ("IBAN SK31 1200 0000 1987 4263 7541 please", "IBAN [IBAN] please"),
        ("card 4111 1111 1111 1111 exp", "card [CARD] exp"),
        ("call +421 905 123 456 / 0905 123 456 / (555) 123-4567", "call [PHONE] / [PHONE] / [PHONE]"),
        ("Hauptstraße 12, 10115 Berlin", "[ADDRESS], 10115 Berlin"),
        ("Hlavná ulica 5 and ul. Mierová 7/2", "[ADDRESS] and [ADDRESS]"),
        ("HQ: 1600 Pennsylvania Ave. NW", "HQ: [ADDRESS] NW"),
        # Secret-shaped inputs are assembled at runtime so the repository's secret scanner
        # (gitleaks, CI "security") never sees a key-like literal in the source.
        (
            f"token {'sk-' + 'proj-' + 'abcdefghijklmnopqrstuvwx'} and {'AK' + 'IA' + 'ABCDEFGHIJKLMNOP'}",
            "token [SECRET] and [SECRET]",
        ),
        (f"Authorization: {'Bear' + 'er '}{'abcdefghijklmnopqrstuvwxyz012345'}", "Authorization: [SECRET]"),
        ("db password: hunter2hunter2", "db password: [SECRET]"),
        (
            f"-----BEGIN RSA {'PRIVATE'} KEY-----\nMIIabc\n-----END RSA {'PRIVATE'} KEY----- done",
            "[SECRET] done",
        ),
        (f"jwt {'eyJ' + 'hbGciOiJIUzI1NiJ9'}.{'eyJ' + 'zdWIiOiIxIn0'}.c2lnbmF0dXJl end", "jwt [SECRET] end"),
    ],
)
def test_examples(raw: str, expected: str) -> None:
    assert redact_text(raw).text == expected


@pytest.mark.parametrize(
    "text",
    [
        "Spring 2026 collection, launch 15.12.2026 10.30",
        "via 3 channels, the best. 10 tips, test drive 10 cars",
        "price 1,500.50 EUR, budget 1 500 000, order 1234567, id 123456789012, ISO 9001",
        "Outdoor gear for DE, AT — task-management-for-small-teams, risk-free trial",
        "Secret: our sauce. Password reset flow.",
    ],
)
def test_marketing_text_is_left_alone(text: str) -> None:
    result = redact_text(text)
    assert result.text == text and not result.counts


def test_request_is_copied_and_every_text_location_redacted() -> None:
    request = LlmRequest(
        contents=[
            types.Content(role="user", parts=[types.Part(text="from jane@shop.example")]),
            types.Content(
                role="model",
                parts=[types.Part(function_call=types.FunctionCall(name="f", args={"q": "call 0905 123 456"}))],
            ),
            types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            name="f", response={"rows": [{"contact": "bob@shop.example"}], "n": 3}
                        )
                    )
                ],
            ),
        ],
        config=types.GenerateContentConfig(system_instruction="Never use sk-" + "x" * 24),
    )
    redacted, counts = redact_request(request)
    assert redacted.contents[0].parts[0].text == "from [EMAIL]"  # type: ignore[index]
    assert redacted.contents[1].parts[0].function_call.args == {"q": "call [PHONE]"}  # type: ignore[index,union-attr]
    assert redacted.contents[2].parts[0].function_response.response == {  # type: ignore[index,union-attr]
        "rows": [{"contact": "[EMAIL]"}],
        "n": 3,
    }
    assert redacted.config.system_instruction == "Never use [SECRET]"
    assert counts == {"email": 2, "phone": 1, "secret": 1}
    assert request.contents[0].parts[0].text == "from jane@shop.example"  # original untouched  # type: ignore[index]


# ---------------------------------------------------------------- properties
_word = st.text(alphabet=st.characters(whitelist_categories=("Ll", "Lu")), min_size=1, max_size=12)
_prose = st.lists(_word, max_size=30).map(" ".join)
_local = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789._+-", min_size=1, max_size=20).filter(
    lambda s: s[0].isalnum()
)
_label = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=12)
_tld = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=6)
_email = st.builds(lambda u, d, t: f"{u}@{d}.{t}", _local, _label, _tld)
_secret = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", min_size=24, max_size=48)


@settings(max_examples=200)
@given(_prose, _email, _prose)
def test_property_emails_never_survive(before: str, email: str, after: str) -> None:
    out = redact_text(f"{before} {email} {after}").text
    assert email not in out and "@" not in out


@settings(max_examples=200)
@given(_prose, _secret, _prose)
def test_property_secret_keys_never_survive(before: str, secret: str, after: str) -> None:
    out = redact_text(f"{before} sk-{secret} {after}")
    assert secret not in out.text and out.counts["secret"] == 1


@settings(max_examples=200)
@given(_label, _tld, st.lists(_label, max_size=3), _secret)
def test_property_url_query_values_never_survive(host: str, tld: str, path: list[str], value: str) -> None:
    url = f"https://{host}.{tld}/{'/'.join(path)}?session={value}#frag"
    out = redact_text(f"open {url} now").text
    assert value not in out and "frag" not in out
    assert f"https://{host}.{tld}/" in out


@settings(max_examples=300)
@given(_prose)
def test_property_plain_prose_is_unchanged(text: str) -> None:
    assert redact_text(text).text == text


@settings(max_examples=300)
@given(st.text(max_size=200))
def test_property_idempotent(text: str) -> None:
    once = redact_text(text).text
    assert redact_text(once).text == once
