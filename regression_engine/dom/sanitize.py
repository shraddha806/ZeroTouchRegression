"""Scrubbing of captured DOM data before it is stored.

The in-page recorder already never reads field values. This module removes
what remains risky: credentials and tokens in URL query strings or
fragments, field values in the accessibility snapshot, and any test data
secret that still appears in captured text.
"""

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from regression_engine.redaction import Redactor

REDACTED = "REDACTED"
SENSITIVE_PARAM = re.compile(
    r"token|auth|session|sid|key|secret|pass|pwd|code|sig|signature|jwt|otp|nonce|state|credential|saml|ticket",
    re.IGNORECASE,
)
URL_FIELDS = {"href", "url", "action", "src", "page_url", "url_before", "url_after"}
ARIA_FIELD_LINE = re.compile(r"^\s*- (?:textbox|searchbox|spinbutton)\b")
ARIA_FIELD_VALUE = re.compile(r"^(\s*- (?:textbox|searchbox|spinbutton)\b(?:\s+\"(?:[^\"\\]|\\.)*\")?(?:\s+\[[^\]]*\])*)\s*:.*$")
MAX_ARIA_CHARS = 100_000


def sanitize_url(url: str | None) -> str | None:
    if not url or url.startswith(("data:", "about:", "blob:", "javascript:")):
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = urlencode(
        [(k, REDACTED if SENSITIVE_PARAM.search(k) else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)],
        safe="/:",
    )
    fragment = parts.fragment
    if "=" in fragment and SENSITIVE_PARAM.search(fragment):
        fragment = REDACTED
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, fragment))


def has_sensitive_url_param(text: str) -> bool:
    return any(SENSITIVE_PARAM.search(name) for name in re.findall(r"[?&#]([^=&#\s\"']+)=", text))


def sanitize_data(value: Any, redactor: Redactor, key: str | None = None) -> Any:
    """Recursively sanitize URLs in URL-like fields and redact test data secrets everywhere."""
    if isinstance(value, dict):
        return {k: sanitize_data(v, redactor, k) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_data(v, redactor, key) for v in value]
    if isinstance(value, str):
        if key in URL_FIELDS:
            value = sanitize_url(value)
        return redactor.text(value)
    return value


def strip_field_values(snapshot: str) -> str:
    """Drop what users typed from an ARIA snapshot: inline values and child lines of text fields."""
    kept: list[str] = []
    field_indent: int | None = None
    for line in snapshot.splitlines():
        indent = len(line) - len(line.lstrip())
        if field_indent is not None:
            if indent > field_indent:
                continue
            field_indent = None
        match = ARIA_FIELD_VALUE.match(line)
        if match:
            line = match.group(1)
        if ARIA_FIELD_LINE.match(line):
            field_indent = indent
        kept.append(line)
    return "\n".join(kept)


def sanitize_aria_snapshot(snapshot: str | None, redactor: Redactor) -> str | None:
    if not snapshot:
        return snapshot
    snapshot = strip_field_values(snapshot)
    if len(snapshot) > MAX_ARIA_CHARS:
        snapshot = snapshot[:MAX_ARIA_CHARS] + "\n# truncated"
    return redactor.text(snapshot)
