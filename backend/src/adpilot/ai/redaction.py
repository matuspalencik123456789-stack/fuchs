"""Deterministic redaction before any external model call (AI_DATA_HANDLING.md §4, ADR-0020).

Applied by the model router to every request it sends to an external provider, whatever the
data classification — so every agent gets it without relying on prompts. Rules, in order:

1. Secrets (API keys, tokens, private keys, `password=...`) → ``[SECRET]``; any match is logged
   as a security event (count only, never the value).
2. URLs → scheme + host[:port] + path; userinfo, query string and fragment are dropped (they
   often carry identifiers). The reduced URL is shielded from the later rules.
3. Email addresses → ``[EMAIL]``.
4. IBAN-shaped strings (country code, 2 check digits, 11–30 more characters) → ``[IBAN]``.
   Matched by shape, not checksum: a false positive only costs a little context.
5. Payment-card-like numbers (13–19 digits passing the Luhn check) → ``[CARD]``.
6. Phone numbers (9–15 digits, international prefix, leading 0, or a NANP-style layout)
   → ``[PHONE]``.
7. Street addresses → ``[ADDRESS]``: a street-type word with a house number (``Hauptstraße 12``,
   ``Hlavná ulica 5``, ``12 Main Street``). Addresses without a street-type word (e.g.
   ``Hlavná 12``) are NOT detected; crawled content is limited to marketing pages for that
   reason (§4 rule 3).

Person names are not detectable reliably and are not handled here (§4 rule 3).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from google.adk.models.llm_request import LlmRequest
from google.genai import types

SECRET, URL, EMAIL, CARD, IBAN, PHONE, ADDRESS = "secret", "url", "email", "card", "iban", "phone", "address"

_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?<![\w-])eyJ[\w-]{5,}\.eyJ[\w-]{5,}\.[\w-]{5,}"),  # JWT
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"\bAIza[\w-]{35}"),  # Google API key
    re.compile(r"\bsk-[\w-]{20,}"),  # OpenAI / Anthropic style secret keys
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,})"),  # GitHub tokens
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),  # Slack tokens
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe secret / restricted keys
    re.compile(r"(?i)\bbearer\s+[\w.~+/-]{20,}=*"),
]
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|secret|client[_-]?secret|password|passwd|access[_-]?token)(\s*[:=]\s*)['\"]?[^\s'\"]{8,}['\"]?"
)
_URL = re.compile(r"\b(?:https?|ftp)://[^\s<>\"'`]+", re.I)
_URL_TRAILING = ".,;:!?)]}'\""
_EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b")
# Digits or "(0xx)" groups, joined by at most one separator character each — so a list such as
# "0905 123 456 / 0911 222 333" splits into two candidates instead of one 18-digit run.
_PHONE = re.compile(r"(?<![\w+])(?:\+|00)?(?:\(\d{1,4}\)|\d)(?:[ .\-/]?(?:\(\d{1,4}\)|\d)){7,16}(?![\w])")
_NANP = re.compile(r"^\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}$")
# Street-type words glued to the street name (German) or standing on their own (Slovak), with
# the house number after the name; English addresses put the number first.
_STREET_GLUED = r"stra(?:ß|ss)e|str\.|gasse|weg|platz|allee"
_STREET_WORD = r"ulica|ul\.|námestie|nám\.|cesta|trieda"
_ADDRESS_NAME_FIRST = re.compile(
    # Only the street-type word is case-insensitive; the optional street name before a
    # stand-alone street word must be capitalised ("Hlavná ulica 5", not "and ul. ...").
    rf"(?:\b[A-Za-zÀ-ž-]*(?i:{_STREET_GLUED})|(?:\b[A-ZÀ-Ž][\w-]*\s+)?\b(?i:{_STREET_WORD}))"
    rf"(?:\s+[A-Za-zÀ-ž.-]+){{0,2}}\s+\d{{1,5}}[a-z]?(?:/\d{{1,5}}[a-z]?)?\b"
)
_ADDRESS_NUMBER_FIRST = re.compile(
    r"\b\d{1,5}[a-z]?\s+(?:[A-Z][\w.-]*\s+){1,3}"
    r"(?:Street|Avenue|Road|Boulevard|Lane|Drive|Court|Way|Place|St|Ave|Rd|Blvd|Ln|Dr|Ct)\b\.?"
)
_SHIELD = re.compile("(\\d+)")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


@dataclass
class Redaction:
    text: str
    counts: Counter[str] = field(default_factory=Counter)


def _reduce_url(raw: str) -> str:
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        if not host:
            return "[URL]"
        if ":" in host:
            host = f"[{host}]"  # IPv6 literal
        netloc = f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        return "[URL]"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, "", ""))


def redact_text(text: str) -> Redaction:
    counts: Counter[str] = Counter()
    shielded: list[str] = []

    def sub(pattern: re.Pattern[str], kind: str, replace: Callable[[re.Match[str]], str | None], s: str) -> str:
        def _one(m: re.Match[str]) -> str:
            out = replace(m)
            if out is None:
                return m.group(0)
            counts[kind] += 1
            return out

        return pattern.sub(_one, s)

    for pattern in _SECRET_PATTERNS:
        text = sub(pattern, SECRET, lambda m: "[SECRET]", text)
    text = sub(_SECRET_ASSIGNMENT, SECRET, lambda m: f"{m.group(1)}{m.group(2)}[SECRET]", text)

    def _url(m: re.Match[str]) -> str:
        raw = m.group(0)
        stripped = raw.rstrip(_URL_TRAILING)
        tail = raw[len(stripped) :]
        reduced, emails = _EMAIL.subn("[EMAIL]", _reduce_url(stripped))  # e.g. /users/jane@doe.example
        counts[EMAIL] += emails
        shielded.append(reduced)
        return f"{len(shielded) - 1}{tail}"

    text = sub(_URL, URL, _url, text)
    text = sub(_EMAIL, EMAIL, lambda m: "[EMAIL]", text)

    def _iban(m: re.Match[str]) -> str | None:
        return "[IBAN]" if 15 <= len(m.group(0).replace(" ", "")) <= 34 else None

    text = sub(_IBAN, IBAN, _iban, text)

    def _card(m: re.Match[str]) -> str | None:
        digits = re.sub(r"\D", "", m.group(0))
        return "[CARD]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else None

    text = sub(_CARD, CARD, _card, text)

    def _phone(m: re.Match[str]) -> str | None:
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        if not 9 <= len(digits) <= 15:
            return None
        if raw.startswith(("+", "00", "0", "(0")) or _NANP.match(raw):
            return "[PHONE]"
        return None

    text = sub(_PHONE, PHONE, _phone, text)
    text = sub(_ADDRESS_NAME_FIRST, ADDRESS, lambda m: "[ADDRESS]", text)
    text = sub(_ADDRESS_NUMBER_FIRST, ADDRESS, lambda m: "[ADDRESS]", text)
    text = _SHIELD.sub(lambda m: shielded[int(m.group(1))], text)
    return Redaction(text=text, counts=counts)


def _redact_value(value: Any, counts: Counter[str]) -> Any:
    if isinstance(value, str):
        r = redact_text(value)
        counts.update(r.counts)
        return r.text
    if isinstance(value, dict):
        return {k: _redact_value(v, counts) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_value(v, counts) for v in value]
    return value


def _redact_content(content: types.Content, counts: Counter[str]) -> None:
    for part in content.parts or []:
        if part.text:
            part.text = _redact_value(part.text, counts)
        if part.function_call is not None and part.function_call.args:
            part.function_call.args = _redact_value(part.function_call.args, counts)
        if part.function_response is not None and part.function_response.response:
            part.function_response.response = _redact_value(part.function_response.response, counts)


def redact_request(request: LlmRequest) -> tuple[LlmRequest, Counter[str]]:
    """A redacted deep copy of `request`; the original (and ADK's session) is left untouched."""
    counts: Counter[str] = Counter()
    copy = request.model_copy(deep=True)
    for content in copy.contents:
        _redact_content(content, counts)
    instruction = copy.config.system_instruction if copy.config else None
    if isinstance(instruction, str):
        copy.config.system_instruction = _redact_value(instruction, counts)
    elif isinstance(instruction, types.Content):
        _redact_content(instruction, counts)
    return copy, counts
