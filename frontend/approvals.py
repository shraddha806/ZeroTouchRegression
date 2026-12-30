"""Show and approve generated scripts that a script run would otherwise skip."""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.config import get_settings
from regression_engine.models import ScriptApproval
from regression_engine.test_plan import TestPlanReader, case_fingerprint
from regression_engine.utils import text_sha256, utc_now

PLANS = ROOT / "test_plans"


def _plan(plan_id: str):
    match = next((path for path in PLANS.glob("*") if path.stem == plan_id and path.is_file()), None)
    if match is None:
        raise ValueError("Choose a test plan.")
    return TestPlanReader(get_settings()).read(match)


def _problem(plan, case, registry: ScriptRegistry) -> str | None:
    manifest = registry.existing(plan.plan_id, case.id)
    if manifest is None:
        return None
    version = manifest.latest
    path = registry.script_path(manifest, version)
    if not path.is_file():
        return "The script file is missing."
    if version.file_sha256 and text_sha256(path.read_text(encoding="utf-8")) != version.file_sha256:
        return "The script was changed after it was generated."
    if version.plan_fingerprint and version.plan_fingerprint != case_fingerprint(plan, case):
        return "The test case changed after the script was generated."
    return None


def waiting_approvals(plan_id: str) -> dict:
    plan = _plan(plan_id)
    settings = get_settings()
    registry = ScriptRegistry(settings.scripts_dir)
    waiting = []
    blocked = []
    for case in plan.test_cases:
        manifest = registry.existing(plan.plan_id, case.id)
        if manifest is None:
            continue
        version = manifest.latest
        if version.is_approved(settings.script_auto_approve):
            continue
        problem = _problem(plan, case, registry)
        item = {
            "id": case.id,
            "name": case.name,
            "version": version.version,
            "reason": problem or "This script is waiting for approval, so a script run will skip it.",
        }
        if problem:
            blocked.append(item)
        else:
            waiting.append(item)
    return {"plan_id": plan.plan_id, "waiting": waiting, "blocked": blocked}


def approve_waiting(plan_id: str) -> dict:
    plan = _plan(plan_id)
    settings = get_settings()
    registry = ScriptRegistry(settings.scripts_dir)
    approver = getpass.getuser()
    approved = []
    refused = []
    for case in plan.test_cases:
        manifest = registry.existing(plan.plan_id, case.id)
        if manifest is None:
            continue
        version = manifest.latest
        if version.is_approved(settings.script_auto_approve):
            continue
        problem = _problem(plan, case, registry)
        if problem:
            refused.append({"id": case.id, "reason": problem})
            continue
        registry.approve(
            manifest,
            version,
            ScriptApproval(
                approved_by=approver,
                approved_at=utc_now(),
                note="Approved from the demo page.",
            ),
        )
        approved.append(case.id)
    result = waiting_approvals(plan_id)
    result["approved"] = approved
    result["refused"] = refused
    return result
