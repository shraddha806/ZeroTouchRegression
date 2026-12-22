# 6. Data Layer

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## Summary

There is **no database, no ORM and no migrations**. The data layer is:

1. **Input files:** Zero Touch test plans in `test_plans/` (JSON, `.txt`, `.md`). They are read-only.
2. **Pydantic models** in `regression_engine/models.py`. These are the schema. Every file the engine writes is a
   `model.model_dump(mode="json")` of one of these models.
3. **Output files** under `ZTR_OUTPUT_DIR` (default `output/`): JSON, JSONL, PNG, ZIP, XLSX and the generated
   `.py` scripts.

Writes go through `utils.write_json(path, data)`. It writes to a temporary file, then calls `os.replace`, so
writes are atomic. Readers can safely read `status.json` while a run is in progress.

The authoritative, verbatim schema is `regression_engine/models.py` (see
[source/02-core.md](source/02-core.md)). This page summarises it.

## Output layout (the "tables")

```text
output/
├── runs/<run_id>/<case_id>/                 AI execution of one test case  (AIBrowserAgent / ExecutionRecorder)
│   ├── execution.json                       TestCaseResult (rewritten after every step)
│   ├── locators.json                        LocatorMap
│   ├── dom/NN_<step>.json                   DomSnapshot per step (no input values)
│   ├── screenshots/00_start.png, NN_<step>.png, NN_<step>_failure_full.png, 99_expected_results.png
│   └── agent_workspace/                     browser-use workspace (its own files; downloads)
├── generated_scripts/
│   ├── index.json                           "plan/case" -> latest script, manifest, approval, last execution
│   └── <plan_id>/<case_id>/                 safe_name()d folder names
│       ├── manifest.json                    ScriptManifest (every version, newest last)
│       └── test_<case>_v001.py, _v002.py    generated Playwright scripts (append-only)
├── script_runs/<run_id>/<plan_id>/<case_id>/   Playwright execution (ScriptRunner)
│   ├── execution.log                        pytest stdout/stderr (redacted)
│   ├── result.json                          raw result written by the script (ZTR_RESULT_FILE)
│   ├── junit.xml                            pytest JUnit XML
│   ├── pytest.ini                           private ini for this run
│   ├── <step>_failure.png, <step>_failure_dom.json   on failure only
│   └── trace.zip                            on failure only (ZTR_SCRIPT_TRACE)
├── recovery/<recovery_id>/<plan_id>/<case_id>/
│   ├── original_failure/execution_result.json + artifacts/   copy of the failed run
│   └── attempt_N/attempt.json, evidence.json, analysis_prompt.md, script.diff
├── reports/
│   ├── regression_<run_id>.json / .xlsx     RegressionReport (complete workflow)
│   ├── playwright_<run_id>_<plan_id>.json   ScriptRunReport (per plan)
│   ├── playwright_<run_id>.xlsx             Excel of a run-scripts run (all plans)
│   └── recovery_<recovery_id>_<plan_id>.json   RecoveryReport
├── pipeline/<run_id>/
│   ├── status.json                          RegressionReport, live (finished=false while running)
│   ├── plans/NN_<plan file>                 byte-for-byte copy of each plan as executed
│   └── <plan>/<case>/error.log              traceback of an unexpected error (redacted)
└── history/executions.jsonl                 HistoryEntry per test case per run (append-only)
```

ID formats:

| ID | Format | Created by |
|---|---|---|
| `run_id` | `%Y%m%d-%H%M%S-<4 hex>`, local time, e.g. `20261210-143005-a1b2` | `main.new_run_id()` |
| `recovery_id` | `rec-<run_id>` | `main.run_recovery`, `RegressionPipeline` |
| Recovery agent run | `<recovery_id>-a<attempt>` | `RecoveryEngine` |
| Element refs | `E1`, `E2`, ... per test case | `locators/store.py` |
| Script file | `test_<safe lowercase case id>_v%03d.py` | `codegen/registry.py` |

## Entity relationships

```mermaid
erDiagram
    TestPlan ||--|| TestSuite : suite
    TestPlan ||--o{ TestCase : test_cases
    TestPlan ||--o{ TestDataValue : test_data
    TestCase ||--o{ TestStep : steps
    TestCase ||--o{ TestDataValue : test_data
    TestCaseResult ||--o{ StepResult : step_results
    TestCaseResult ||--o{ ExpectationCheck : expected_results
    StepResult ||--o{ ActionRecord : actions
    StepResult ||--o{ ExpectationCheck : checks
    StepResult ||--o{ AgentCell : agent_cells
    LocatorMap ||--o{ StepLocatorRecord : steps
    LocatorMap ||--o{ CapturedElement : elements
    StepLocatorRecord ||--o{ Interaction : interactions
    CapturedElement ||--o{ LocatorCandidate : locators
    ScriptManifest ||--o{ ScriptVersion : versions
    ScriptVersion ||--o{ ExpectedResultCoverage : expected_results
    ScriptVersion |o--o| ScriptApproval : approval
    ScriptVersion |o--o| RecoveryLink : recovery
    ScriptRunReport ||--o{ ScriptCaseResult : results
    ScriptCaseResult ||--o{ ScriptStepResult : steps
    ScriptCaseResult ||--|| ReproductionCheck : reproduction
    RecoveryReport ||--o{ CaseRecovery : results
    CaseRecovery ||--o{ RecoveryAttempt : attempts
    RecoveryAttempt |o--o| FailureAnalysis : analysis
    RecoveryAttempt |o--o| AgentInvestigation : investigation
    RecoveryAttempt |o--o| ScriptCorrection : correction
    RegressionReport ||--o{ PlanRun : plans
    PlanRun ||--o{ CaseRun : cases
    CaseRun ||--o{ StageRecord : stages
    CaseRun ||--o{ ExpectedResultOutcome : expected_results
```

## Enumerations

| Enum | Values | Used in |
|---|---|---|
| `ActionType` | `navigate`, `click`, `fill`, `select`, `hover`, `press`, `wait`, `assert_visible`, `assert_text`, `assert_url` | `TestStep.action` |
| `DataSource` | `plan`, `env_reference`, `env_override` | `TestDataValue.source` |
| `Severity` | `error`, `warning`, `info` | `ValidationIssue` |
| `LocatorStrategy` (priority order) | `role`, `label`, `placeholder`, `test_id`, `css`, `xpath` | `LocatorCandidate` |
| `VerifiedBy` | `playwright`, `in_page` | `LocatorCandidate` |
| `InteractionSource` | `recorded`, `agent_reported` | `Interaction` |
| `Status` (AI execution, lowercase) | `pending`, `running`, `passed`, `failed`, `recovered`, `skipped`, `error` | `StepResult`, `TestCaseResult` |
| `ExecutedBy` | `agent`, `engine` | steps and actions |
| `FailureClassification` | `locator_change`, `timing`, `browser_state`, `application_defect`, `test_data`, `environment`, `unknown`. The first three are the `AUTOMATION_ISSUES`. | analysis, recovery, pipeline |
| `GenerationStatus` | `generated`, `unchanged`, `skipped`, `rejected` | `GenerationResult` |
| `AssertionSource` | `expected_result`, `plan_assertion`, `action_state`, `navigation`, `dialog` | assertion counts |
| `ScriptRunStatus` | `PASSED`, `FAILED` (an assertion failed), `BLOCKED` (not executed), `ERROR` (could not complete) | Playwright execution |
| `ScriptStepStatus` | `PASSED`, `FAILED`, `ERROR`, `NOT_RUN` | `ScriptStepResult` |
| `RecoveryStatus` | `RECOVERED`, `FAILED` (confirmed defect), `NEEDS_REVIEW` | recovery |
| `PipelineStage` | `plan_reading`, `plan_validation`, `ai_execution`, `dom_capture`, `locator_identification`, `script_generation`, `script_validation`, `playwright_execution`, `failure_classification`, `ai_recovery`, `final_result` | `StageRecord` |
| `StageStatus` | `PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `SKIPPED`, `ERROR` | `StageRecord` |
| `CaseStatus` (final verdict) | `PENDING`, `RUNNING`, `PASSED`, `RECOVERED`, `FAILED`, `NEEDS_REVIEW`, `BLOCKED`, `ERROR` | `CaseRun`, history, Excel |

## Input schema: the normalized test plan

Every input format is converted to this model (`TestPlan`). JSON keys are aliased (see
[Core logic](07-core-logic.md#test-plan-normalization)).

| Model | Field | Type | Notes |
|---|---|---|---|
| `TestPlan` | `suite` | `TestSuite` | `id` (the plan ID), `name`, `description`, `version`, `metadata` |
| | `application_url` | str? | from the plan, else `ZTR_BASE_URL` |
| | `application_url_source` | str? | `plan` or `env` |
| | `preconditions` | list[str] | |
| | `test_data` | dict[str, `TestDataValue`] | plan-level |
| | `test_cases` | list[`TestCase`] | |
| | `source_path` | str? | |
| | `load_issues` | list[`ValidationIssue`] | issues found while reading |
| `TestCase` | `id`, `name`, `description`, `priority`, `tags`, `preconditions`, `test_data`, `expected_results` (list[str]), `steps`, `metadata` | | case-level test data overrides plan-level (`effective_test_data`) |
| `TestStep` | `id`, `order`, `description` (required), `action` (`ActionType`?), `target`, `value` (may contain `{{placeholders}}`), `expected_result`, `timeout_ms`, `metadata` | | |
| `TestDataValue` | `key`, `value` (`SecretStr`?), `sensitive`, `source`, `env_var` | | serializes as `****` when sensitive; `reveal()` gives the raw value |
| `ValidationIssue` | `severity`, `path` (e.g. `test_cases[TC-1].steps[S2].value`), `message` | | |

Minimal valid JSON plan (`test_plans/sample_login_plan.json`):

```json
{
  "plan_id": "TP-0001",
  "name": "Login smoke regression",
  "base_url": "https://example.com",
  "test_data": { "username": "demo_user", "password": "${APP_PASSWORD}" },
  "test_cases": [
    {
      "id": "TC-LOGIN-001",
      "title": "Valid user can log in",
      "tags": ["smoke"],
      "expected_results": ["The dashboard is shown"],
      "steps": [
        { "id": "S1", "action": "navigate", "description": "Open the login page", "value": "/login" },
        { "id": "S2", "action": "fill", "description": "Enter the username", "target": "Username input field", "value": "{{username}}" },
        { "id": "S3", "action": "fill", "description": "Enter the password", "target": "Password input field", "value": "{{password}}" },
        { "id": "S4", "action": "click", "description": "Submit the login form", "target": "Login button",
          "expected_result": "The dashboard is shown" }
      ]
    }
  ]
}
```

(The committed sample stores `"password": "demo_password"` in plain text, which the validator reports as a
warning. The example above shows the recommended `${VAR}` form.)

## AI execution records

**`execution.json` = `TestCaseResult`**

| Field | Type | Meaning |
|---|---|---|
| `run_id`, `plan_id`, `test_case_id`, `name` | str | |
| `status` | `Status` | `passed` only if every step passed and every case-level expected result is met |
| `application_url`, `started_at`, `finished_at`, `duration_ms` | | |
| `browser` | dict | e.g. engine, channel, headless, viewport |
| `step_results` | list[`StepResult`] | see below |
| `expected_results` | list[`ExpectationCheck`] | case-level verification (`expected`, `actual`, `met`, `method` = `agent`/`url_check`/`text_check`) |
| `page_events`, `screenshots` | list[str] | |
| `usage` | dict | LLM token usage / cost reported by browser-use |
| `artifacts_dir`, `locators_file` | str? | |
| `plan_fingerprint` | str? | `case_fingerprint(plan, case)` at execution time; the generator refuses to generate from a stale execution |
| `error`, `generated_script_path` | str? | |

**`StepResult`:** `step_id`, `order`, `description`, `action`, `status`, `executed_by` (`agent`/`engine`),
`expected_result`, `actual_result`, timing fields, `url_before`, `url_after`, `page_title`, `actions`
(`ActionRecord`: `sequence`, `action`, `target`, `value`, `outcome`, `executed_by`), `elements` (`ElementRef`),
`checks`, `page_events`, `screenshots`, `agent_status`, `agent_turns`, `agent_cells` (`AgentCell`: `index`,
`code`, `output`), `element_refs` (keys into `locators.json`), `dom_snapshot`, `error`.

**`locators.json` = `LocatorMap`:** `schema_version` ("1.0"), `run_id`, `plan_id`, `test_case_id`,
`test_case_name`, `application_url`, `generated_at`, `locator_priority`, `steps` (`StepLocatorRecord`: plan step
fields plus `executed_by`, `status`, URLs, `dom_snapshot`, `interactions`, `agent_actions`), `elements` (dict
`E<n>` -> `CapturedElement`: `ref`, `page_url`, `descriptor` (`ElementDescriptor`, never contains field values;
`value_present` and `sensitive` flags only), `locators` (`LocatorCandidate`: `strategy`, `args`,
`playwright_python`, `playwright_js`, `match_count`, `unique`, `verified_by`, `stable`, `notes`, `rank`),
`recommended`, `needs_review`, `used_in_steps`).

`Interaction`: `sequence`, `step_id`, `action` (click, fill, select, check, uncheck, choose, press, submit or
verify), `element_ref`, `events`, `page_url`, `details`, `trusted` (true = real user input from CDP; false =
events created by page JavaScript), `source` (`recorded` / `agent_reported`).

**`dom/NN_<step>.json` = `DomSnapshot`:** `label`, `step_id`, `url` (sensitive query parameters redacted),
`title`, `captured_at`, `interactive_elements` (list[`ElementDescriptor`]), `truncated`, `aria_snapshot` (field
values stripped).

## Generated scripts

**`manifest.json` = `ScriptManifest`:** `plan_id`, `test_case_id`, `test_case_name`, `latest_version` (highest
number ever written), `versions` (list[`ScriptVersion`]). The `latest` property is the newest version that has
not been withdrawn. That is the version that gets executed.

**`ScriptVersion`**

| Field | Meaning |
|---|---|
| `version`, `file`, `generated_at`, `generator_version` | |
| `content_sha256` | sha256 of imports + body (excludes the header and metadata); identical content = `unchanged`, no new file |
| `file_sha256` | sha256 of the whole file (CRLF-normalized); the runner and `approve` refuse an edited file |
| `source_run_id`, `source_execution` | the passed AI execution the script came from |
| `confirmed_by_runs` | later AI runs that produced the same content |
| `plan_source`, `plan_fingerprint` | the script is stale (BLOCKED) if the case's fingerprint changes |
| `assertion_counts` | by `AssertionSource` |
| `expected_results` | `ExpectedResultCoverage` (`step_id`, `expected`, `assertions` list): which plan expected results are asserted |
| `review_required`, `warnings` | review-required scripts need `approve` even with auto-approval |
| `approval` | `ScriptApproval` (`approved_by`, `approved_at`, `note`) |
| `first_execution`, `last_execution` | `ScriptExecutionRecord` (`run_id`, `status`, `executed_at`, `duration_ms`, `report`) |
| `recovery` | `RecoveryLink` (`recovery_id`, `replaces_version`, `failed_run_id`, `failed_step_id`, `classification`) |
| `withdrawn` | reason; withdrawn versions are kept but never executed |

**Generated script contract** (module-level names read by the runner through the AST, never imported):

| Name | Content |
|---|---|
| `SCRIPT` | dict: plan/case IDs and names, version, generator version, source run, fingerprint, ... |
| `APP_URL` | `os.environ.get("ZTR_APP_URL") or "<plan url>"` |
| `TEST_DATA` | `{key: (env_var, plan_value_or_None)}`. `None` = sensitive, taken from the environment only |
| `VIEWPORT`, `TIMEOUT_MS`, `NAVIGATION_TIMEOUT_MS` | |
| `STEPS` | list of `(step_id, description, [expected results as written], function)`; the first is `START` (open the application), the last may be `EXPECTED` (case-level expected results) |
| `test_<case>()` | pytest entry point; asserts `result["status"] == "passed"` |
| `main()` | standalone entry (`--headed`, `--browser`, `--result`, `--artifacts`) |

**`result.json` written by a script:** `script` (the `SCRIPT` dict), `app_url`, `browser`, `headless`, `status`
(`passed`/`failed`/`error`), `started_at`, `finished_at`, `duration_ms`, `error`, `missing_test_data`, `trace`,
`steps[]` (`step_id`, `description`, `expected_results`, `status` = `passed`/`failed`/`error`/`skipped`,
`started_at`, `duration_ms`, `url`, `error`, `traceback`, `browser_log`, `screenshot`, `dom`).

## Reports

**`playwright_<run>_<plan>.json` = `ScriptRunReport`:** `report_type` = `"playwright_execution"`, `run_id`,
`plan_id`, `plan_name`, `plan_source`, timing, `environment`, `summary` (`ScriptRunSummary`: `total`, `passed`,
`failed`, `blocked`, `error`, `reproduced`, `not_reproduced`, `not_verified`), `results` (list[`ScriptCaseResult`]).

**`ScriptCaseResult`:** IDs, `status`, `reason`, `script`, `script_version`, `generator_version`,
`script_sha256`, `initial_execution`, `reproduction` (`ReproductionCheck`: `source_run_id`, `source_execution`,
`ai_status`, `ai_duration_ms`, `reproduced`, `summary`), timing (`duration_ms` includes pytest start-up;
`script_duration_ms` is measured by the script), `app_url`, `browser`, `headless`, `command`, `exit_code`,
`preconditions`, `steps` (`ScriptStepResult`: `step_id`, `description`, `expected_results`, `status`,
`actual_result`, `started_at`, `duration_ms`, `url_after`, `error`, `screenshot`, `browser_log`, `dom_snapshot`,
`ai_status`, `ai_actual_result`, `ai_duration_ms`, `reproduced`), `assertion_failures` (`AssertionFailure`:
`step_id`, `expected_results`, `message`, `details`), `screenshots`, `trace`, `artifacts_dir`, `log_file`,
`result_file`, `junit_file`, `warnings`.

**`recovery_<rec>_<plan>.json` = `RecoveryReport`:** `report_type` = `"recovery"`, `recovery_id`, `plan_id`,
`plan_name`, `source_report`, `llm`, `max_attempts`, timing, `summary` (`total`, `recovered`, `failed`,
`needs_review`), `results` (list[`CaseRecovery`]: `original_failure` (`OriginalFailure`), `classification`,
`ai_analysis` (`FailureAnalysis`: `classification`, `confidence` high/medium/low, `automation_issue`, `summary`,
`evidence`, `suggested_correction`, `affected_step_id`), `suggested_correction`, `updated_script`
(`ScriptCorrection`: `generation_status`, `reason`, `previous_version`, `new_version`, `script`, `changed_steps`,
`locator_changes` [`step_id`, `before`, `after`], `diff`, `diff_file`), `attempts` (`RecoveryAttempt`: `attempt`,
timing, `failure_run_id`, `failure_step_id`, `failure_reason`, `signals`, `analysis`, `analysis_error`,
`analysis_usage`, `investigation` (`AgentInvestigation`), `classification`, `decision`, `correction`,
`execution`, `artifacts_dir`), `final_status`, `final_reason`, `final_execution`,
`expected_results_validated`, timing).

**`regression_<run>.json` and `pipeline/<run>/status.json` = `RegressionReport`:** `report_type` =
`"regression"`, `run_id`, timing, `finished`, `llm`, `options` (plan, case_ids, tags, app_url, recover,
ai_only), `environment` (engine/python version, platform, browser, headless, app URL override, auto_recovery,
ai_only, max attempts, auto-approve, output dir), `summary` (`RegressionSummary`: `plans`, `total`, `passed`,
`recovered`, `failed`, `needs_review`, `blocked`, `error`), `plans` (`PlanRun`: `source`, `plan_id`,
`plan_name`, `source_sha256`, `preserved_copy`, `plan_unchanged`, `stages`, `validation_issues`, `cases`
(`CaseRun`), `playwright_report`, `recovery_report`, `error`), `script_versions` (`ScriptPreservation`:
`checked`, `preserved`, `problems`), `history_file`, `status_file`, `excel_file`, `warnings`.

**`CaseRun`:** IDs, `status`, `reason`, `previous_status`, `current_stage`, timing, `stages`
(`StageRecord`), `ai_run_id`, `ai_status`, `ai_execution`, `expected_results` (`ExpectedResultOutcome`:
`step_id` or `EXPECTED`, `expected`, `actual`, `met`, `duration_ms`), `locators_file`, `script`,
`script_version`, `playwright_status`, `playwright_reason`, `playwright_artifacts`,
`failure_classification`, `failure_classified_by` (`rules` or `ai_recovery`), `recovery_status`,
`recovered_script_version`, `error_log`.

**`history/executions.jsonl` = one `HistoryEntry` per line:** `run_id`, `recorded_at`, `plan_id`,
`plan_source`, `test_case_id`, `test_case_name`, `status`, `reason`, `previous_status`, `duration_ms`,
`ai_status`, `playwright_status`, `script_version`, `recovery_status`, `failure_classification`, `report`.

## Excel sheets (`reporting/excel.py`, openpyxl)

| Workbook | Sheets | Summary columns |
|---|---|---|
| `regression_<run>.xlsx` (complete workflow; rewritten after every test case) | `Summary`, `Results`, `Run` | Plan, Test Case ID, Test Case, Result (PASS/FAIL/...), Status, Reason, Duration (s), Previous Status, Expected Results Met |
| `playwright_<run>.xlsx` (`run-scripts`; rewritten after every plan) | `Summary`, `Results`, `Run` | Plan, Test Case ID, Test Case, Result, Reason, Script (`vN`), Duration (s), Expected Results Passed |

`Results` (both workbooks): Test Case ID, Test Case, Step (`Test case` for case-level), Expected Result, Actual
Result, Result (PASS / FAIL / NOT VERIFIED; for scripts, expected results without an assertion are marked as not
automated), Step Duration (s), Test Case Result. `Run`: run ID, mode/model, start/finish, plans, counts, pass rate
of executed cases. Result cells are colour-coded.
If the file is open in Excel (`PermissionError`), it is saved under a new name with a time suffix.

## Seed data / fixtures

| File | Purpose |
|---|---|
| `test_plans/sample_login_plan.json` | Example plan; its URL (`https://example.com`) has no login page, so it is not runnable as is. |
| `test_plans/DeepAI.txt` | Real Zero Touch text plan: 5 chatbot-evaluation test cases (`S1-TC1` ... `S1-TC5`) against `https://deepai.org/chat`. |
| `tests/demo_app/demo_plan.json` | `DEMO-SELFTEST`, 1 test case (12 steps) for the local demo app. Needs `DEMO_PASSWORD`. |
| `tests/fixtures/deepai_text_plan.txt` | Copy of the DeepAI plan for parser tests. |

## Retention and cleanup

Nothing is ever deleted automatically. `output/` grows with every run (screenshots, traces, agent workspaces).
Clean it manually. Delete `output/runs`, `output/script_runs` and `output/recovery` freely. **Keep
`output/generated_scripts`**: it holds the scripts and their approvals. Keep `output/history` too, which is
needed for "previous status".
