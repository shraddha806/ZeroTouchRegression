"""Removal of test data secret values from anything the engine stores."""

from typing import Any

REDACTED = "****"
MIN_SECRET_LENGTH = 3


class Redactor:
    def __init__(self, secrets: dict[str, str]) -> None:
        self.values = sorted(
            {v for v in secrets.values() if v and len(v) >= MIN_SECRET_LENGTH}, key=len, reverse=True
        )

    def text(self, value: str | None) -> str | None:
        if not value:
            return value
        for secret in self.values:
            value = value.replace(secret, REDACTED)
        return value

    def data(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.data(v) for v in value]
        if isinstance(value, dict):
            return {k: self.data(v) for k, v in value.items()}
        return value
