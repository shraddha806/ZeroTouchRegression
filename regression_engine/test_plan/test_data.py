"""Test data flattening, environment variable resolution and secret detection.

Sensitive values never need to live in the Zero Touch plan. Two mechanisms
supply them from the environment (or `.env`):

* Reference: the plan value is `${VAR_NAME}` (or `{"env": "VAR_NAME"}`) and
  is replaced by that environment variable.
* Override: `ZTR_TESTDATA_<KEY>` replaces the value of key `<KEY>` without
  editing the plan, e.g. `ZTR_TESTDATA_PASSWORD` or, for nested keys,
  `ZTR_TESTDATA_USERS_ADMIN_PASSWORD` for `users.admin.password`.

Any value that comes from the environment is treated as sensitive, as is
any key whose name looks like a credential.
"""

import json
import re
from collections.abc import Mapping
from typing import Any

from pydantic import SecretStr

from regression_engine.models import DataSource, TestDataValue

OVERRIDE_PREFIX = "ZTR_TESTDATA_"

ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")
SENSITIVE_KEY = re.compile(
    r"password|passwd|passcode|pwd|secret|token|api[_\-]?key|credential|private[_\-]?key"
    r"|otp|cvv|ssn|card[_\-]?number|(^|[._])pin($|[._])",
    re.IGNORECASE,
)


def is_sensitive_key(key: str) -> bool:
    return bool(SENSITIVE_KEY.search(key))


def override_env_name(key: str) -> str:
    return OVERRIDE_PREFIX + re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_").upper()


def find_placeholders(text: str | None) -> list[str]:
    return PLACEHOLDER.findall(text) if text else []


def _is_leaf_marker(value: dict[str, Any]) -> bool:
    keys = set(value)
    return keys in ({"env"}, {"env", "sensitive"}) or ("value" in keys and keys <= {"value", "sensitive"})


def flatten(data: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts/lists into dot-separated keys ('users.admin.password')."""
    if isinstance(data, dict) and not (prefix and _is_leaf_marker(data)):
        flat: dict[str, Any] = {}
        for key, value in data.items():
            flat.update(flatten(value, f"{prefix}.{key}" if prefix else str(key)))
        return flat
    if isinstance(data, list):
        flat = {}
        for index, value in enumerate(data):
            flat.update(flatten(value, f"{prefix}.{index}" if prefix else str(index)))
        return flat
    return {prefix: data} if prefix else {}


def _to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value)


class TestDataResolver:
    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = env

    def resolve(self, raw: Mapping[str, Any]) -> dict[str, TestDataValue]:
        """Resolve a test data mapping (nested or flat) into `TestDataValue`s.

        Missing environment variables produce entries with `value=None`; the
        validator decides whether that is an error.
        """
        return {key: self._resolve_one(key, value) for key, value in flatten(dict(raw)).items()}

    def _resolve_one(self, key: str, raw_value: Any) -> TestDataValue:
        sensitive = is_sensitive_key(key)
        if isinstance(raw_value, dict):
            sensitive = bool(raw_value.get("sensitive", sensitive))
            raw_value = f"${{{raw_value['env']}}}" if "env" in raw_value else raw_value.get("value")

        override = override_env_name(key)
        if override in self.env:
            return TestDataValue(
                key=key,
                value=SecretStr(self.env[override]),
                sensitive=True,
                source=DataSource.ENV_OVERRIDE,
                env_var=override,
            )

        if raw_value is None:
            return TestDataValue(key=key, value=None, sensitive=sensitive)

        text = _to_text(raw_value)
        references = ENV_REFERENCE.findall(text)
        if not references:
            return TestDataValue(key=key, value=SecretStr(text), sensitive=sensitive)

        missing = [name for name in references if name not in self.env]
        resolved = None if missing else ENV_REFERENCE.sub(lambda m: self.env[m.group(1)], text)
        return TestDataValue(
            key=key,
            value=None if resolved is None else SecretStr(resolved),
            sensitive=True,
            source=DataSource.ENV_REFERENCE,
            env_var=", ".join(missing or references),
        )
