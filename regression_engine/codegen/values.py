"""Test data references in generated scripts.

Input values are never copied from the execution: they come from the
plan's step value (`{{placeholders}}` kept as they are) and are resolved
when the script runs. Non-sensitive test data is embedded with the plan's
value as default and can be overridden with `ZTR_TESTDATA_<KEY>`; sensitive
test data is read only from its environment variable and never written to
a script.
"""

import re

from regression_engine.codegen.common import GenerationError, py
from regression_engine.models import DataSource, TestCase, TestDataValue, TestPlan
from regression_engine.test_plan.test_data import PLACEHOLDER, override_env_name

AGENT_SECRET = re.compile(r"^<secret:([A-Za-z0-9_.\-]+)>$")
REDACTED = "****"


class TestDataRefs:
    def __init__(self, plan: TestPlan, case: TestCase) -> None:
        self.entries: dict[str, TestDataValue] = plan.effective_test_data(case)
        self.used: dict[str, TestDataValue] = {}

    def _entry(self, key: str) -> TestDataValue:
        entry = self.entries.get(key)
        if entry is None:
            raise GenerationError(f"placeholder '{{{{{key}}}}}' has no test data in the plan")
        self.used[key] = entry
        return entry

    def keys(self, template: str) -> list[str]:
        return PLACEHOLDER.findall(template or "")

    def expr(self, template: str) -> str:
        """Python expression producing the template's value at run time."""
        keys = self.keys(template)
        for key in keys:
            self._entry(key)
        return f"value({py(template)})" if keys or "{timestamp}" in (template or "") else py(template)

    def is_secret(self, template: str | None) -> bool:
        return any(self._entry(k).sensitive for k in self.keys(template or ""))

    def resolve_public(self, template: str | None) -> str | None:
        """The template's value from the plan, or None if it involves secrets or missing data."""
        if template is None or self.is_secret(template):
            return None
        try:
            return PLACEHOLDER.sub(lambda m: self._entry(m.group(1)).reveal() or "", template)
        except GenerationError:
            return None

    def template_from_agent(self, reported: str | None, sensitive_field: bool) -> str:
        """Turn a value the agent reported typing into a plan-backed template."""
        if reported is None:
            raise GenerationError("the typed value is not in the plan and the agent did not report it")
        match = AGENT_SECRET.match(reported.strip())
        if match or REDACTED in reported:
            key = match.group(1) if match else None
            secrets = [k for k, e in self.entries.items() if e.sensitive]
            if key is None and len(secrets) == 1:
                key = secrets[0]
            if key is None or key not in self.entries:
                raise GenerationError("a secret was typed but it cannot be matched to a test data key")
            return "{{" + key + "}}"
        for key, entry in self.entries.items():
            if not entry.sensitive and entry.reveal() == reported:
                return "{{" + key + "}}"
        if sensitive_field:
            raise GenerationError("a value typed into a sensitive field is not backed by test data")
        if PLACEHOLDER.search(reported):
            raise GenerationError(f"the agent reported an unresolved placeholder as the typed value: {reported!r}")
        return reported

    def env_var(self, key: str) -> str:
        entry = self._entry(key)
        if entry.source == DataSource.ENV_REFERENCE and entry.env_var:
            return entry.env_var
        return override_env_name(key)

    def table(self) -> dict[str, tuple[str, str | None]]:
        """key -> (environment variable, default); secrets have no default."""
        return {
            key: (self.env_var(key), None if entry.sensitive else entry.reveal())
            for key, entry in sorted(self.used.items())
        }

    def secret_values(self) -> dict[str, str]:
        return {k: e.reveal() for k, e in self.entries.items() if e.sensitive and e.reveal()}

    def secret_keys(self) -> list[str]:
        return sorted(k for k, e in self.used.items() if e.sensitive)
