"""Playwright script generation.

Builds a standalone Playwright Python script for a test case from:

- the original test plan: step order, descriptions, step values with their
  `{{placeholders}}`, expected results, preconditions;
- the AI execution record (`execution.json`): only test cases whose
  execution passed, with every step passed, get a script; browser events
  (dialogs, new tabs, navigation) and the agent's reported actions/code;
- the captured DOM information and locators (`locators.json`, `dom/`): the
  interaction sequence, ranked locators, and the page state after each step.

Scripts are not a replay of the agent's actions: actions are filtered and
checked against the plan (see `steps.py`), and assertions are derived from
the plan's expected results and grounded in the captured page state (see
`assertions.py`). A script without at least one assertion derived from the
plan's expected results or assert steps is not generated. Expected results
that could not be asserted are kept in the script verbatim and flagged for
review.

Scripts are saved under `generated_scripts/<plan>/<case>/` with a version
history (see `registry.py`).
"""

from pathlib import Path

from regression_engine.codegen.assertions import Assertion, AssertionPlanner
from regression_engine.codegen.chat_checks import chat_check_lines
from regression_engine.codegen.common import GenerationError, slug
from regression_engine.codegen.evidence import CaseEvidence, EvidenceError, load_evidence, load_execution, url_path
from regression_engine.codegen.expectations import classify_clauses
from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.codegen.render import IMPORTS, ScriptParts, render_body, render_header, render_meta
from regression_engine.codegen.steps import StepBuilder, StepCode
from regression_engine.codegen.values import TestDataRefs
from regression_engine.config import Settings
from regression_engine.models import (
    GENERATOR_VERSION,
    AssertionSource,
    ExpectedResultCoverage,
    GenerationResult,
    GenerationStatus,
    RecoveryLink,
    ScriptVersion,
    Status,
    TestCase,
    TestCaseResult,
    TestPlan,
)
from regression_engine.redaction import Redactor
from regression_engine.test_plan.fingerprint import case_fingerprint
from regression_engine.utils import safe_name, text_sha256, utc_now

MEANINGFUL = (AssertionSource.EXPECTED_RESULT, AssertionSource.PLAN_ASSERTION)


def find_case_dir(runs_dir: Path, plan_id: str, case_id: str, run_id: str | None = None) -> Path | None:
    """The execution directory of a test case: in the given run, or in the most recent run that executed it."""
    if run_id:
        path = runs_dir / run_id / safe_name(case_id)
        return path if (path / "execution.json").is_file() else None
    candidates = []
    for execution in runs_dir.glob(f"*/{safe_name(case_id)}/execution.json"):
        try:
            if load_execution(execution.parent).plan_id == plan_id:
                candidates.append(execution)
        except EvidenceError:
            continue
    return max(candidates, key=lambda p: p.stat().st_mtime).parent if candidates else None


class PlaywrightScriptGenerator:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.registry = ScriptRegistry(settings.scripts_dir)

    def generate(
        self, plan: TestPlan, case: TestCase, case_dir: Path, execution: TestCaseResult | None = None,
        recovery: RecoveryLink | None = None,
    ) -> GenerationResult:
        """Generate (or confirm) the script for one executed test case; `recovery` marks a version made by self-healing."""
        base = {"plan_id": plan.plan_id, "test_case_id": case.id}
        try:
            execution = execution or load_execution(case_dir)
        except EvidenceError as exc:
            return GenerationResult(**base, status=GenerationStatus.SKIPPED, reason=str(exc))

        skip = self._ineligible(plan, case, execution)
        if skip:
            return GenerationResult(**base, status=skip[0], reason=skip[1])
        warnings = []
        fingerprint = case_fingerprint(plan, case)
        if execution.plan_fingerprint is None:
            warnings.append("the execution record has no plan fingerprint; plan changes since the run cannot be detected")

        try:
            evidence = load_evidence(plan, case, case_dir, execution)
            refs = TestDataRefs(plan, case)
            builder = StepBuilder(evidence, refs)
            setup = [builder.build(se) for se in evidence.setup_steps]
            steps = [builder.build(se) for se in evidence.steps]
            case_level = self._case_level(evidence, builder.planner)
            codes = setup + steps + ([case_level] if case_level else [])
            assertions = [a for c in codes for a in c.assertions]
            if not any(a.source in MEANINGFUL for a in assertions):
                raise GenerationError(
                    "no assertion could be derived from the plan's expected results or assert steps, so the script "
                    "would only replay actions" + ("" if self._has_expectations(case) else "; the plan has no expected results")
                )
            warnings += [w for c in codes for w in c.warnings]
            body = render_body(
                slug(case.id), execution.application_url or plan.application_url or "", refs.table(),
                {"width": self.settings.viewport_width, "height": self.settings.viewport_height},
                self.settings.default_timeout_ms, self.settings.navigation_timeout_ms, steps, case_level, setup,
            )
        except (GenerationError, EvidenceError) as exc:
            return GenerationResult(**base, status=GenerationStatus.REJECTED, reason=str(exc))

        counts: dict[str, int] = {}
        for a in assertions:
            counts[a.source.value] = counts.get(a.source.value, 0) + 1
        coverage = []
        for c in codes:
            texts = (c.expected or "").split("\n") if c is case_level else ([c.expected] if c.expected else [])
            for e in texts:
                scriptable, ai_judged = classify_clauses(e)
                clauses = scriptable or ([e] if e and not ai_judged else [])
                matched = [
                    a.code for a in c.assertions
                    if a.expected == e or a.expected in clauses or (a.expected and a.expected in e)
                ]
                note = None
                if ai_judged and not clauses:
                    note = "ai_judged"
                elif ai_judged:
                    note = f"partial_ai_judged:{len(ai_judged)}"
                coverage.append(
                    ExpectedResultCoverage(
                        step_id=c.step_id if c is not case_level else None,
                        expected=e,
                        assertions=matched,
                        note=note,
                    )
                )
        return self.save_rendered(
            plan, case, case_dir, execution, refs, body, coverage, counts, warnings, fingerprint, recovery,
        )

    def save_rendered(
        self,
        plan: TestPlan,
        case: TestCase,
        case_dir: Path,
        execution: TestCaseResult,
        refs: TestDataRefs,
        body: str,
        coverage: list[ExpectedResultCoverage],
        counts: dict[str, int],
        warnings: list[str],
        fingerprint: str,
        recovery: RecoveryLink | None = None,
        generator_note: str | None = None,
    ) -> GenerationResult:
        """Persist a rendered script body as a new version, or confirm an identical one."""
        base = {"plan_id": plan.plan_id, "test_case_id": case.id}
        manifest = self.registry.manifest(plan.plan_id, case.id, case.name or case.id)
        parts = ScriptParts("", IMPORTS, "", body)
        latest = manifest.latest
        result = GenerationResult(**base, status=GenerationStatus.GENERATED, review_required=bool(warnings),
                                  warnings=warnings, assertion_counts=counts)
        if latest and latest.content_sha256 == parts.body_sha256 and latest.plan_fingerprint == fingerprint:
            path = self.registry.confirm(manifest, execution.run_id)
            return result.model_copy(update={"status": GenerationStatus.UNCHANGED, "script_path": str(path),
                                             "version": latest.version})

        version = manifest.latest_version + 1
        file_name = self.registry.file_name(case.id, version)
        source_execution = (case_dir / "execution.json").as_posix()
        generated_at = utc_now()
        meta = {
            "test_case_id": case.id,
            "test_case_name": case.name or case.id,
            "plan_id": plan.plan_id,
            "plan_name": plan.suite.name,
            "plan_source": plan.source_path,
            "plan_fingerprint": fingerprint,
            "script_version": version,
            "generator_version": GENERATOR_VERSION,
            "source_run_id": execution.run_id,
            "source_execution": source_execution,
            "generated_at": generated_at.isoformat(),
            "assertions": counts,
            "review_required": bool(warnings),
        }
        if generator_note:
            meta["generator"] = generator_note
        if recovery:
            meta["recovery"] = recovery.model_dump(mode="json")
        parts.header = render_header(self._header(
            plan, case, execution, refs, version, file_name, generated_at, generator_note,
        ))
        parts.meta = render_meta(meta)
        source = parts.source
        try:
            compile(source, file_name, "exec")
        except SyntaxError as exc:
            return result.model_copy(update={"status": GenerationStatus.REJECTED,
                                             "reason": f"internal error: generated code does not compile: {exc}"})
        if Redactor(refs.secret_values()).text(source) != source:
            return result.model_copy(update={"status": GenerationStatus.REJECTED,
                                             "reason": "the generated script would contain a sensitive test data value"})

        path = self.registry.add(manifest, ScriptVersion(
            version=version,
            file=file_name,
            generated_at=generated_at,
            content_sha256=parts.body_sha256,
            file_sha256=text_sha256(source),
            source_run_id=execution.run_id,
            source_execution=source_execution,
            plan_source=plan.source_path,
            plan_fingerprint=fingerprint,
            assertion_counts=counts,
            expected_results=coverage,
            review_required=bool(warnings),
            warnings=warnings,
            recovery=recovery,
        ), source)
        return result.model_copy(update={"script_path": str(path), "version": version})

    @staticmethod
    def _ineligible(plan: TestPlan, case: TestCase, execution: TestCaseResult) -> tuple[GenerationStatus, str] | None:
        if execution.plan_id != plan.plan_id or execution.test_case_id != case.id:
            return GenerationStatus.REJECTED, (
                f"the execution record is for {execution.plan_id}/{execution.test_case_id}, not {plan.plan_id}/{case.id}"
            )
        if execution.status != Status.PASSED:
            return GenerationStatus.SKIPPED, (
                f"the test case did not pass during AI execution (status: {execution.status.value}, run {execution.run_id})"
            )
        not_passed = [s.step_id for s in [*execution.setup_step_results, *execution.step_results] if s.status != Status.PASSED]
        if not_passed:
            return GenerationStatus.SKIPPED, f"steps did not pass during AI execution: {', '.join(not_passed)}"
        if execution.plan_fingerprint and execution.plan_fingerprint != case_fingerprint(plan, case):
            return GenerationStatus.REJECTED, (
                f"the test case changed in the plan since run {execution.run_id}; execute it again before generating"
            )
        return None

    @staticmethod
    def _has_expectations(case: TestCase) -> bool:
        return bool(case.expected_results) or any(s.expected_result for s in case.steps)

    @staticmethod
    def _case_level(evidence: CaseEvidence, planner: AssertionPlanner) -> StepCode | None:
        expected = evidence.case.expected_results
        if not expected and not chat_check_lines(evidence.case):
            return None
        code = StepCode("EXPECTED", "Verify the test case expected results", "\n".join(expected))
        start = url_path(evidence.steps[0].record.url_before) if evidence.steps else None
        end = url_path(evidence.steps[-1].record.url_after) if evidence.steps else None
        navigated = end if end != start else None
        for text in expected:
            scriptable, ai_judged = classify_clauses(text)
            clauses = scriptable or ([] if ai_judged else [text])
            for clause in clauses:
                assertions = planner.for_expected(clause, evidence.final_snapshot, None, navigated, [])
                assertions.sort(key=lambda a: ".to_have_url(" not in a.code)
                for assertion in assertions:
                    if assertion.emit and assertion.code not in code.lines:
                        code.lines.append(assertion.code)
                    code.assertions.append(assertion)
                if not assertions:
                    code.lines.append(
                        f"# AI-verified (met in AI execution {evidence.execution.run_id}; "
                        f"not scriptable as a Playwright assertion): {clause!r}"
                    )
            for clause in ai_judged:
                code.lines.append(
                    f"# AI-judged (verified during AI execution {evidence.execution.run_id}): {clause!r}"
                )
        for line, message in chat_check_lines(evidence.case):
            if line not in code.lines:
                code.lines.append(line)
                code.assertions.append(Assertion(line, AssertionSource.EXPECTED_RESULT, expected=message))
        return code

    @staticmethod
    def _header(plan: TestPlan, case: TestCase, execution: TestCaseResult, refs: TestDataRefs, version: int,
                file_name: str, generated_at, generator_note: str | None = None) -> list[str]:
        if generator_note:
            origin = [
                "Generated by the Zero Touch Regression Engine with the configured AI model",
                "from the approved test plan and captured AI run artifacts",
                "(execution, locators, DOM snapshots, screenshots).",
                "Do not edit by hand; regenerate it instead.",
            ]
        else:
            origin = [
                "Generated by the Zero Touch Regression Engine from the approved test plan and a passed",
                "AI browser execution. Do not edit by hand; regenerate it instead.",
            ]
        lines = [
            f"Playwright regression script for test case {case.id}: {case.name}",
            "",
            *origin,
            "",
            f"Test case:       {case.id}",
            f"Plan:            {plan.suite.name} [{plan.plan_id}]",
            f"Plan source:     {plan.source_path}",
            f"Script version:  {version} (generator {GENERATOR_VERSION})",
            f"Source run:      {execution.run_id}",
            f"Generated at:    {generated_at.isoformat()}",
        ]
        preconditions = plan.preconditions + case.preconditions
        if preconditions:
            lines += ["", "Preconditions (not automated; must hold before running):"]
            lines += [f"  - {p}" for p in preconditions]
        lines += [
            "",
            "Run:",
            f"  python {file_name} [--headed] [--browser chromium|firefox|webkit] [--result result.json]",
            f"  pytest {file_name}",
            "",
            "Environment:",
            "  ZTR_APP_URL              application URL (default: the URL used during the AI execution)",
        ]
        for key, (env, default) in refs.table().items():
            purpose = f"sensitive test data '{key}' (required)" if default is None else f"overrides test data '{key}'"
            lines.append(f"  {env:<24} {purpose}")
        lines += [
            "  ZTR_RESULT_FILE          write JSON step results to this file",
            "  ZTR_ARTIFACTS_DIR        failure screenshots (default: artifacts/<test case>)",
            "  ZTR_TIMEOUT_MS           action/assertion timeout",
            "  ZTR_HEADLESS=false       show the browser when run by pytest",
            "  ZTR_BROWSER              chromium (default), firefox or webkit when run by pytest",
            "  ZTR_TRACE=true           record a Playwright trace; kept (trace.zip) when the script fails",
        ]
        return lines
