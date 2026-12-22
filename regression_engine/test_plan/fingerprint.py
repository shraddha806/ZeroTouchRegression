"""Fingerprint of a test case as written in the plan.

Stored with every AI execution and every generated script, so a script is
only generated from an execution of the plan as it is now. Sensitive values
are masked before hashing, so changing a secret (or not having it set in
this environment) does not change the fingerprint; the application URL is
excluded so the same plan can be run against other environments.
"""

import hashlib
import json

from regression_engine.models import TestCase, TestDataValue, TestPlan
from regression_engine.redaction import REDACTED
from regression_engine.test_plan.setup import setup_cases


def _entry(value: TestDataValue) -> dict:
    data = value.model_dump(mode="json")
    if value.sensitive:
        data["value"] = REDACTED
    return data


def case_fingerprint(plan: TestPlan, case: TestCase) -> str:
    data = {
        "plan_id": plan.plan_id,
        "preconditions": plan.preconditions,
        "case": case.model_dump(mode="json", exclude={"metadata", "test_data"}),
        "test_data": {k: _entry(v) for k, v in sorted(plan.effective_test_data(case).items())},
    }
    setup = setup_cases(plan, case)
    if setup:
        # A later case's script replays these earlier plan steps, so a change there invalidates it.
        data["setup"] = [
            {"id": other.id, "preconditions": other.preconditions,
             "steps": [s.model_dump(mode="json", exclude={"metadata"}) for s in other.steps]}
            for other in setup
        ]
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return digest.hexdigest()[:16]
