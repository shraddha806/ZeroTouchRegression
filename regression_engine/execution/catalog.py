"""Selection of the approved script for a test case.

A test case's script is the latest version in
`generated_scripts/<plan>/<case>/manifest.json`. It is executed only if:

- it is approved: explicitly (`python main.py approve`), or automatically
  when the generator left nothing for review and ZTR_SCRIPT_AUTO_APPROVE is on;
- the file is unchanged since it was generated (hash recorded in the manifest);
- the test case in the plan is unchanged since the script was generated;
- the sensitive test data it reads from the environment is available.

Otherwise the test case is BLOCKED with the reason. An older version is
never run in place of a newer one that is blocked. Scripts are read and
parsed (never imported or modified) by the engine.
"""

import ast
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.models import ScriptManifest, ScriptVersion, TestCase, TestPlan
from regression_engine.test_plan.fingerprint import case_fingerprint
from regression_engine.utils import text_sha256


class ScriptBlocked(Exception):
    """The test case has no script that may be executed."""

    def __init__(self, reason: str, manifest: ScriptManifest | None = None, version: ScriptVersion | None = None,
                 path: Path | None = None) -> None:
        super().__init__(reason)
        self.reason, self.manifest, self.version, self.path = reason, manifest, version, path


class ScriptInvalid(ScriptBlocked):
    """The script file exists but is not a runnable generated script."""


@dataclass
class ApprovedScript:
    manifest: ScriptManifest
    version: ScriptVersion
    path: Path
    meta: dict[str, Any]
    test_data: dict[str, tuple[str, str | None]]
    supplied_env: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def read_script_tables(source: str) -> tuple[dict[str, Any], dict[str, tuple[str, str | None]], list[str]]:
    """`SCRIPT`, `TEST_DATA` and the pytest test functions of a generated script, without executing it."""
    tree = ast.parse(source)
    tables: dict[str, Any] = {}
    tests = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("SCRIPT", "TEST_DATA"):
                tables[node.targets[0].id] = ast.literal_eval(node.value)
        elif isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            tests.append(node.name)
    if "SCRIPT" not in tables or "TEST_DATA" not in tables or not tests:
        raise ValueError("SCRIPT, TEST_DATA or the pytest test function is missing")
    return tables["SCRIPT"], tables["TEST_DATA"], tests


def script_step_functions(source: str) -> dict[str, str]:
    """Step ID -> source code of the step's function, from the script's `STEPS` table."""
    tree = ast.parse(source)
    functions = {node.name: ast.get_source_segment(source, node) or "" for node in tree.body
                 if isinstance(node, ast.FunctionDef)}
    steps = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "STEPS" for t in node.targets):
            for entry in getattr(node.value, "elts", []):
                if isinstance(entry, ast.Tuple) and len(entry.elts) == 4 and isinstance(entry.elts[3], ast.Name):
                    step_id = ast.literal_eval(entry.elts[0])
                    steps[str(step_id)] = functions.get(entry.elts[3].id, "")
    return steps


class ScriptCatalog:
    def __init__(self, registry: ScriptRegistry, auto_approve: bool, environ: Mapping[str, str]) -> None:
        self.registry = registry
        self.auto_approve = auto_approve
        self.environ = environ

    def approved_script(self, plan: TestPlan, case: TestCase, require_approval: bool = True) -> ApprovedScript:
        """The script to execute for a test case; raises `ScriptBlocked` with the reason otherwise.

        `require_approval=False` is only for validating a correction made by the recovery engine, whose
        result is not accepted unless the version is approved.
        """
        try:
            manifest = self.registry.existing(plan.plan_id, case.id)
        except RuntimeError as exc:
            raise ScriptBlocked(str(exc)) from exc
        if manifest is None:
            raise ScriptBlocked(
                "no generated script: scripts are generated only for test cases that passed AI execution "
                f"(python main.py execute or generate --case {case.id})"
            )
        version = manifest.latest
        path = self.registry.script_path(manifest, version)
        blocked = {"manifest": manifest, "version": version, "path": path}

        if require_approval and not version.is_approved(self.auto_approve):
            why = (f"the generator flagged {len(version.warnings)} item(s) for review" if version.review_required
                   else "automatic approval is off, ZTR_SCRIPT_AUTO_APPROVE=false")
            raise ScriptBlocked(
                f"script v{version.version} is awaiting approval: {why}. Review {path.name}, then run: "
                f"python main.py approve {plan.source_path or plan.plan_id} --case {case.id}", **blocked
            )
        if not path.is_file():
            raise ScriptBlocked(f"script file {path} is missing", **blocked)
        source = path.read_text(encoding="utf-8")
        warnings = []
        if version.file_sha256 is None:
            warnings.append(f"script v{version.version} predates file hashes; edits since generation cannot be detected")
        elif text_sha256(source) != version.file_sha256:
            raise ScriptBlocked(
                f"{path.name} was modified after it was generated; generated scripts are executed only as generated "
                "(restore the file or regenerate the script)", **blocked
            )
        if version.plan_fingerprint and version.plan_fingerprint != case_fingerprint(plan, case):
            raise ScriptBlocked(
                f"the test case changed in the plan since script v{version.version} was generated; "
                "execute it with the AI agent again to generate a new script", **blocked
            )
        try:
            meta, test_data, _ = read_script_tables(source)
        except (SyntaxError, ValueError) as exc:
            raise ScriptInvalid(f"{path.name} is not a runnable generated script: {exc}", **blocked) from exc
        if meta.get("test_case_id") != case.id:
            raise ScriptInvalid(f"{path.name} is for test case {meta.get('test_case_id')!r}, not {case.id}", **blocked)

        supplied, missing = self._secrets(plan, case, test_data)
        if missing:
            raise ScriptBlocked(
                "sensitive test data is not available; set the environment variable(s): " + ", ".join(missing), **blocked
            )
        return ApprovedScript(manifest, version, path, meta, test_data, supplied, warnings)

    def _secrets(self, plan: TestPlan, case: TestCase,
                 test_data: dict[str, tuple[str, str | None]]) -> tuple[dict[str, str], list[str]]:
        """Secrets the script reads from the environment: taken from the environment, else from the plan's resolved test data."""
        entries = plan.effective_test_data(case)
        supplied, missing = {}, []
        for key, (env_var, default) in test_data.items():
            if default is not None or self.environ.get(env_var) is not None:
                continue
            entry = entries.get(key)
            if entry is not None and entry.reveal() is not None:
                supplied[env_var] = entry.reveal()
            else:
                missing.append(env_var)
        return supplied, sorted(set(missing))
