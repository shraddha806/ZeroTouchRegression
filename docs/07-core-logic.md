# 9. Core Business Logic

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

This page explains every non-trivial rule, with the critical code quoted **verbatim** from the files (as of this
writing). The complete source of every file is in [source/](source/README.md).

## 9.1 Status model: how a verdict is reached

Four status families exist. Do not mix them up.

| Family | Values | Decided by |
|---|---|---|
| AI execution `Status` (lowercase) | passed / failed / skipped / error (+ pending, running, recovered) | `agent/recorder.py::_case_status` |
| Script run `ScriptRunStatus` | PASSED / FAILED / BLOCKED / ERROR | `execution/results.py::classify` and `execution/catalog.py` |
| Recovery `RecoveryStatus` | RECOVERED / FAILED / NEEDS_REVIEW | `recovery/ai_recovery.py::_attempt` |
| Final `CaseStatus` | PASSED / RECOVERED / FAILED / NEEDS_REVIEW / BLOCKED / ERROR | `pipeline.py::_stages` |

**AI execution status** (`regression_engine/agent/recorder.py`):

```python
    def _case_status(self) -> Status:
        statuses = {s.status for s in self.result.step_results}
        if self.result.error or Status.ERROR in statuses or statuses & {Status.PENDING, Status.RUNNING}:
            return Status.ERROR
        if Status.FAILED in statuses or any(c.met is False for c in self.result.expected_results):
            return Status.FAILED
        if Status.RECOVERED in statuses:
            return Status.RECOVERED
        if statuses <= {Status.PASSED}:
            return Status.PASSED
        return Status.ERROR
```

Note: a test case whose steps all passed but has **skipped** steps resolves to `ERROR` (the last line).

**Mapping to the final status** (`regression_engine/pipeline.py`):

```python
RECOVERY_TO_CASE = {
    RecoveryStatus.RECOVERED: CaseStatus.RECOVERED,
    RecoveryStatus.FAILED: CaseStatus.FAILED,
    RecoveryStatus.NEEDS_REVIEW: CaseStatus.NEEDS_REVIEW,
}
AI_TO_CASE = {Status.FAILED: CaseStatus.FAILED, Status.SKIPPED: CaseStatus.BLOCKED}
```

Any other non-passed AI status maps to `ERROR`. The full decision tree is the flowchart in
[Architecture](02-architecture.md#the-complete-workflow-python-mainpy---plan-plan).

**Excel/terminal "Result" column:** `PASSED` and `RECOVERED` count as PASS. `FAILED` is FAIL. The other statuses
are shown by name.

## 9.2 Test plan normalization

`TestPlanReader` (`test_plan/reader.py`) resolves `PLAN` as:

1. the path as given;
2. the same name inside `ZTR_TEST_PLANS_DIR`;
3. name + each supported suffix (`.json`, `.txt`, `.md`). So `DeepAI` finds `test_plans/DeepAI.txt`.

A directory means every supported file in it. `.txt`/`.md` files go to `text_plan.parse_text_plan`; JSON goes to
`normalizer.PlanNormalizer`.

**JSON normalization** (`normalizer.py`):

- Every key is converted to snake_case (`testCases`, `Test Cases` and `test_cases` all become `test_cases`). The
  first matching alias wins:

  | Field | Aliases |
  |---|---|
  | suite ID | `suite_id`, `plan_id`, `id` |
  | suite name | `suite_name`, `plan_name`, `name`, `title` |
  | application URL | `application_url`, `app_url`, `base_url`, `url`, `target_url` (also under `environment`/`application`); else `ZTR_BASE_URL` |
  | test cases | `test_cases`, `cases`, `tests`, `scenarios`, or a top-level list |
  | steps | `steps`, `test_steps` |
  | test data | `test_data`, `data`, `variables` |
  | expected results | `expected_results`/`expected_result`/`acceptance_criteria` per case; `expected_result`/`expected` per step |

  A suite may be nested under `test_suite`/`suite`/`test_plan`.
- Unknown keys are kept in `metadata`.
- Action aliases (`ACTION_ALIASES`), e.g. `type` becomes `fill`, `goto` becomes `navigate`, `verify_text` becomes
  `assert_text`.
- A step may be a plain string (it becomes the description).
- `${VAR}` inside step text is rewritten to `{{VAR}}`, backed by an environment test data entry.

**Text plans** (`text_plan.py`): the Zero Touch markdown export maps as follows.

| In the text | Becomes |
|---|---|
| `# <name>`, `OBJECTIVE:`, `BASE_URL:` | plan name, description, application URL |
| `\| **Test Plan ID** \| <id> \|` | plan ID (else the file name) |
| `## GLOBAL PRECONDITIONS` | plan preconditions |
| `### TEST CASE <id>: <name>` | a test case, with its `**Preconditions:**` and `**Expected Result (high level):**` bullets |
| `**STEP <n>: <title>**` with `**Steps:**` | step `S<n>`: the title and the numbered list, verbatim |
| `**Validations:**` | the step's expected result |
| `**Failure Conditions:**`, `**On Failure:**`, `**Test Data:**`, other sections | metadata |
| `## ASSUMPTIONS & QUESTIONS FOR HUMAN` | metadata, plus a validation warning |
| a STEP that only compiles a "... Summary Report" | not executed; metadata, plus a warning |

**Test data** (`test_plan/test_data.py`, verbatim):

```python
OVERRIDE_PREFIX = "ZTR_TESTDATA_"

ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")
SENSITIVE_KEY = re.compile(
    r"password|passwd|passcode|pwd|secret|token|api[_\-]?key|credential|private[_\-]?key"
    r"|otp|cvv|ssn|card[_\-]?number|(^|[._])pin($|[._])",
    re.IGNORECASE,
)
```

Resolution order for each (flattened, dot-separated) key:

1. `ZTR_TESTDATA_<KEY>` in the environment. It is used and always sensitive (`env_override`).
2. Otherwise, a value containing `${VAR}` takes the environment value. It is always sensitive (`env_reference`).
   A missing variable leaves `value=None`, which the validator reports as an error.
3. Otherwise the plan value, sensitive if the key name matches `SENSITIVE_KEY` (the validator warns that it is in
   plain text).

The object forms `{"env": "VAR"}` and `{"value": ..., "sensitive": true}` are also accepted.

**Validation** (`test_plan/validator.py`):

| Severity | Rule |
|---|---|
| error | no application URL, or not http(s) |
| error | no test cases; a case without steps; a step without a description |
| error | duplicate case or step IDs (case-insensitive) |
| error | `fill`/`select`/`press`/`assert_text`/`assert_url`/`navigate` step without a value |
| error | `{{placeholder}}` without test data; test data without a value (unset env var) |
| warning | no expected results anywhere in a case |
| warning | a description with fewer than 3 words, or vague wording (`etc`, `as needed`, `TBD`, `...`, ending with `?`, ...) |
| warning | `click`/`fill`/`select`/`hover` without a target |
| warning | a sensitive value in plain text in the plan; a missing case name |
| (load issues) | issues found while reading (text plan sections, assumptions) |

**Fingerprint** (`test_plan/fingerprint.py`, verbatim). It ties executions and scripts to the plan text:

```python
def case_fingerprint(plan: TestPlan, case: TestCase) -> str:
    data = {
        "plan_id": plan.plan_id,
        "preconditions": plan.preconditions,
        "case": case.model_dump(mode="json", exclude={"metadata", "test_data"}),
        "test_data": {k: _entry(v) for k, v in sorted(plan.effective_test_data(case).items())},
    }
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return digest.hexdigest()[:16]
```

Sensitive values are masked before hashing, and the application URL is excluded. So changing a secret, or
running against another environment, does not invalidate scripts. **Any edit to a case's steps, names or expected
results does.**

## 9.3 AI execution (`agent/browser_agent.py`)

1. `ControlledBrowserSession` launches Playwright **Chromium only**, with a temporary profile, the configured
   viewport and `--remote-debugging-port`. It records console messages, page errors, failed requests, dialogs and
   popups as `page_events`.
2. `DomCapture` exposes the binding `__ztrRecord` and injects `dom/recorder.js` as an init script (every page and
   frame). The recorder reports user events (`isTrusted` true/false). `window.__ztr` offers `refOf`, `has`,
   `describeSelector` and `inventory` for locator verification and snapshots. Field values are never read.
3. The engine navigates to the application URL and takes `screenshots/00_start.png`.
4. For each step, within budgets (`ZTR_STEP_TIMEOUT_S` per step, `ZTR_TEST_CASE_TIMEOUT_S` per case, and at least
   `MIN_STEP_BUDGET_S = 5` seconds left):
   - A `navigate` step with a URL is performed by the engine (`page.goto`). Only if it has an expected result does
     the agent verify it, using `verification_task`.
   - Any other step is sent to **one browser-use `Agent` per test case**. It is created on the first step with
     `Browser(cdp_url=..., keep_alive=True, allowed_domains=[app host, *ZTR_ALLOWED_DOMAINS])`,
     `output_model_schema=StepReport`, `sensitive_data`, `extend_system_message=RULES + outline`,
     `reasoning=ZTR_LLM_REASONING` and `judge=False`. Later steps call `agent.add_new_task(step_task)`. Each run is
     `agent.run(max_steps=ZTR_MAX_AGENT_STEPS, timeout=...)`, wrapped in a hard `asyncio.wait_for` with
     `HARD_TIMEOUT_GRACE_S = 60`.
   - The agent writes Python cells (`click`, `type_text`, `type_secret('name')`, `js(...)`, `cdp(...)`,
     `page_info()`, ...) that drive the real page. The cells and their outputs are stored as `agent_cells`.
   - `_apply_outcome` turns the `StepReport` into a status. If the report's status is not "passed",
     `expected_result_met` is false, any check is not met, or the agent's `success` is false, the step is
     **FAILED**. No report at all means **ERROR**.
   - `_engine_checks`: for `assert_url`/`assert_text` with a non-secret value, Playwright re-checks the URL or page
     text after the agent claimed success. The agent cannot "pass" a check the page does not satisfy.
   - After each step: settle, URL/title, screenshot (plus a full-page one on failure), locator capture and DOM
     snapshot. `execution.json` is rewritten.
5. A failed step stops the case (the remaining steps are SKIPPED) unless `ZTR_CONTINUE_ON_FAILURE=true`. An
   ERROR, an agent timeout or an agent crash (`agent_unusable`) always stops it.
6. If every step passed, the case-level expected results are verified by one more agent task
   (`verification_task`: "Do not perform any action that changes the application").

**The agent's rules** (`agent/prompts.py`, verbatim, first part):

```text
You are the execution engine of an automated regression test. You execute an approved test case one step at a
time, in a real browser, and report exactly what you observed.

Rules:
- Execute exactly the step you are given. Never perform later steps early, never repeat earlier steps unless the
step says so, and never invent extra steps, test data or test cases.
- Use only the values given in the step. Enter a value shown as <secret:name> only with type_secret('name'); never
type, print, read back or guess a secret.
- Stay on the application under test. Do not open other websites or search the web.
- Interact the way a user would. Do not work around application defects: if the page shows an error, an element
is missing or disabled, or the result differs from what is expected, report it as observed. Do not retry with
different data, and do not change the page with JavaScript (no setting hidden fields, removing overlays, enabling
disabled controls or calling page functions). Reading the page with js() is fine.
```

The rest of `RULES` describes how to operate buttons, inputs, native `<select>` elements, checkboxes, modals,
JavaScript dialogs (`cdp('Page.handleJavaScriptDialog', accept=...)`) and tabs, and the report format.

**The step task** (verbatim):

```python
def step_task(step: AgentStepInstruction, total_steps: int) -> str:
    expected = step.expected_result or "none stated: confirm the action took effect"
    return (
        f"Execute step {step.order} of {total_steps} [{step.step_id}] and nothing else:\n"
        f"{step.instruction}\n"
        f"Expected result: {expected}\n"
        "Then finish with the step report."
    )
```

**`StepReport`** (the agent's structured output): `status` (passed / failed / blocked), `actions_performed`
(`action`, `target`, `value` (a secret's name, never its value), `outcome`), `elements_used` (description, role,
accessible_name, tag, text, attributes, css_selector), `actual_result`, `expected_result_met`, `checks`
(`expected`, `actual`, `met`), `failure_reason`.

## 9.4 Locator identification (`locators/`)

For each element the recorder saw the agent use, `LocatorIdentifier.candidates` builds candidates in this
priority: `get_by_role(role, name=..., exact=True)` (skipped for generic roles such as `generic`, `presentation`,
`none`, `paragraph`, `group`, `region`), then `get_by_label`, `get_by_placeholder`, `get_by_test_id` (only for the
`data-testid` attribute), CSS, and XPath. Candidates that would contain a secret or a sensitive URL parameter are
dropped. The counts are verified in the page (`DomCapture`), then ranked (verbatim):

```python
    @staticmethod
    def rank(candidates: list[LocatorCandidate]) -> list[LocatorCandidate]:
        """Order candidates: unique first, then stable, then by locator priority. Drops non-matching ones."""
        kept = [c for c in candidates if c.match_count != 0]
        order = {id(c): i for i, c in enumerate(kept)}
        kept.sort(key=lambda c: (not c.unique, not c.stable, LOCATOR_PRIORITY.index(c.strategy), order[id(c)]))
        for i, c in enumerate(kept, start=1):
            c.rank = i
        return kept

    @staticmethod
    def recommend(ranked: list[LocatorCandidate]) -> tuple[LocatorCandidate | None, bool]:
        """The recommended locator and whether the element needs human review."""
        for c in ranked:
            if c.unique and c.stable:
                return c, False
        for c in ranked:
            if c.unique:
                return c, True
        return (ranked[0] if ranked else None), True
```

What counts as "stable":

- **Text** is unstable if it is longer than 80 characters or matches `\d{3,}|\d+[.,:/]\d+`, which looks like
  changing numbers.
- **CSS/XPath** is unstable when it is a position-based path.

`LocatorManager` (`locators/manager.py`) groups recorder events into interactions per step
(`dom/interactions.py`: `group_events`, `infer_action`). It keeps `trusted` (real input) and untrusted (page-made)
events. It stores agent-reported actions **except page actions** (`navigate`, `wait`, `scroll`, screenshot, ...),
which are not element interactions. `ElementStore` assigns `E1`, `E2`, ... and writes `locators.json`.

## 9.5 Script generation (`codegen/`)

**Eligibility** (`script_generator.py::_ineligible`, verbatim):

```python
        if execution.plan_id != plan.plan_id or execution.test_case_id != case.id:
            return GenerationStatus.REJECTED, (...)
        if execution.status != Status.PASSED:
            return GenerationStatus.SKIPPED, (
                f"the test case did not pass during AI execution (status: {execution.status.value}, run {execution.run_id})"
            )
        not_passed = [s.step_id for s in execution.step_results if s.status != Status.PASSED]
        if not_passed:
            return GenerationStatus.SKIPPED, f"steps did not pass during AI execution: {', '.join(not_passed)}"
        if execution.plan_fingerprint and execution.plan_fingerprint != case_fingerprint(plan, case):
            return GenerationStatus.REJECTED, (
                f"the test case changed in the plan since run {execution.run_id}; execute it again before generating"
            )
        return None
```

**Step code** (`steps.py`, `StepBuilder.build`). It is built from what the in-page recorder **observed**, not from
the agent's code:

- During `assert_*` steps, interactions are dropped (verification must not change the page).
- Clicks that only focused a field the step then typed into are dropped. For repeated identical inputs, only the
  last counts. Untrusted (page-made) fills that follow a trusted action on the same element are dropped.
- The plan action must have been observed (`REQUIRED_FOR_PLAN_ACTION`): a `fill` step needs a fill, `click` needs
  a click/check/uncheck, and so on. Otherwise the generation is **REJECTED**.
- Input values come from the plan step value as `value("{{key}}")` / `data("key")`. They are never read from the
  browser.
- Agent-reported page actions (`navigate`, `wait`, `scroll`, `screenshot`) become verifications, not element
  actions.
- JavaScript dialogs and popups seen in the step's events become `with t.dialog(accept, message):` /
  `with t.popup():` around the triggering action. Navigation becomes a URL assertion using `path_pattern()`, which
  matches any host, so `--app-url` works.
- Locators: the recommended one, plus one structurally different unique and stable fallback chained with
  `.or_(...)` (`locator_expression`).

**Assertions** (`assertions.py`, `AssertionPlanner`). Every assertion must be grounded in the DOM snapshot taken
right after the step, when the agent judged the expected result as met. Sources, in order:

1. quoted text (`'Profile saved'`) that was visible, scoped to the element that showed it;
2. elements named in the text (headings, dialogs, buttons, fields), in their observed state (visible, checked,
   selected option, enabled/disabled, empty/filled);
3. element kinds named in the text ("the checkbox is checked"), resolved to the element the step used;
4. elements that disappeared ("closes", "no longer shown") between snapshots;
5. the page navigated to, when the text talks about a page;
6. the page title, when the text mentions "title" and quotes words of it;
7. facts (dates such as `July 21, 1969` or `21 July 1969`, proper names, numbers) that the page showed, scoped to
   the main content. Text the test case typed itself never counts as a fact, and generic words are excluded
   (`NOT_FACTS`). Dates get a tolerant regex (`date_pattern`) for format differences. Generated content gets
   `RESPONSE_TIMEOUT = "max(TIMEOUT_MS, 60_000)"`.

Each assertion carries the expected result as its failure message. An expected result with no assertion is
written as a `# REVIEW:` comment plus a warning. Warnings set `review_required`, which means the script needs
`approve`. If **no** meaningful assertion exists, the generation is **REJECTED** ("the script would only replay
actions").

**Versioning** (`registry.py`):

- `content_sha256 = sha256(IMPORTS + body)`. The same hash with the same fingerprint means `UNCHANGED`: the run ID
  is added to `confirmed_by_runs` and no new file is written.
- Otherwise the next version is written. Existing files are never overwritten (`RuntimeError` if one exists).
- Before saving, the source must `compile()`. A `Redactor` built from the secret test data values must find
  nothing; otherwise the result is REJECTED: "would contain a sensitive test data value".

## 9.6 Script execution (`execution/`)

**Gate** (`catalog.py::approved_script`). It checks, in order, and raises `ScriptBlocked` (or `ScriptInvalid`):

1. a manifest exists with a non-withdrawn latest version (else: "no generated script ...");
2. it is approved (`version.approval` or `auto_approve and not review_required`). Else: "awaiting approval ...
   python main.py approve ...";
3. the file exists, and `text_sha256(file) == file_sha256`. Else: "was modified after it was generated";
4. the stored fingerprint equals the current `case_fingerprint`. Else: "the test case changed in the plan ...";
5. the `SCRIPT`/`TEST_DATA`/`test_*` names can be read through `ast` (never imported). Else: ScriptInvalid;
6. `SCRIPT["test_case_id"]` equals the case ID;
7. every sensitive `TEST_DATA` entry (default `None`) is in the environment, or resolvable from the plan's test
   data. Resolved values are passed only to the child process environment.

An older version is never run instead of a blocked newer one. The runner turns `ScriptBlocked` into **BLOCKED**
and `ScriptInvalid` into **ERROR**.

**Run** (`runner.py::run_case`):

1. Optional HTTP preflight with `urllib` (`ZTR_SCRIPT_PREFLIGHT`). Unreachable means BLOCKED.
2. Artifacts go to `output/script_runs/<run>/<plan>/<case>/`. A private `pytest.ini` is written there.
3. `process.py` runs (verbatim):
   ```python
   [sys.executable, "-m", "pytest", str(script),
    "-c", str(ini), "--rootdir", str(ini.parent), "--confcutdir", str(script.parent),
    "--import-mode=importlib", "-p", "no:cacheprovider",
    "-s", "-q", "--tb=short", "-o", "junit_family=xunit2", "--junitxml", str(junit)]
   ```
   The working directory is the artifacts folder. The process starts in a new process group (Windows) or a new
   session (POSIX). The private ini contains only `[pytest]` and `python_classes =`. The environment is the
   parent's environment (including any LLM API keys) plus the resolved secrets, plus `ZTR_APP_URL` (the `--app-url`
   override, else the plan's current URL), `ZTR_RESULT_FILE`, `ZTR_ARTIFACTS_DIR`, `ZTR_TIMEOUT_MS`, `ZTR_NAVIGATION_TIMEOUT_MS`,
   `ZTR_HEADLESS`, `ZTR_BROWSER`, `ZTR_TRACE`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONIOENCODING=utf-8` and
   `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`. Afterwards, every text artifact is redacted in place.
   The preflight counts any HTTP answer, including 4xx/5xx (`HTTPError`), as reachable.
4. On timeout (`ZTR_SCRIPT_TIMEOUT_S`), the whole process tree is killed (`taskkill /T /F` on Windows, `os.killpg`
   on POSIX).
5. The log, `result.json` and JUnit XML are read and redacted. Steps are compared with the source AI execution
   (`reproduced`). The manifest's `first_execution`/`last_execution` are recorded.

**Classification** (`results.py::classify`, verbatim):

```python
def classify(raw: dict[str, Any] | None, process: ProcessOutcome, junit: JunitOutcome, log_file: Path,
             timeout_s: int) -> Classification:
    if process.timed_out:
        return Classification(ScriptRunStatus.ERROR, f"the script did not finish within {timeout_s}s and was stopped")
    if raw is None:
        detail = junit.message or log_tail(log_file) or "no output"
        return Classification(ScriptRunStatus.ERROR, f"the script produced no results (pytest: {process.exit_meaning}): {detail}")
    status = raw.get("status")
    failed = next((s for s in raw.get("steps") or [] if s.get("status") in ("failed", "error")), None)
    if status == "passed":
        if process.exit_code == 0 and junit.outcome in ("passed", None):
            return Classification(ScriptRunStatus.PASSED, None)
        return Classification(ScriptRunStatus.ERROR, f"the script reported success but pytest did not "
                                                     f"({process.exit_meaning}): {junit.message or log_tail(log_file)}")
    if status == "failed" and failed:
        message, _ = split_assertion(failed.get("error") or "")
        return Classification(ScriptRunStatus.FAILED, f"assertion failed at {failed['step_id']}: {message}")
    if status == "error" and raw.get("missing_test_data"):
        return Classification(ScriptRunStatus.BLOCKED, raw.get("error"))
    if failed:
        first = (failed.get("error") or "unknown error").splitlines()[0]
        return Classification(ScriptRunStatus.ERROR, f"{failed['step_id']} could not be completed: {first}")
    return Classification(ScriptRunStatus.ERROR, raw.get("error") or f"the script ended with status {status!r}")
```

Inside a generated script:

- an `AssertionError` in a step means `failed`;
- any other exception (a Playwright timeout, an element not found) means `error`;
- the script stops at the first non-passed step, takes a full-page screenshot and a DOM capture (no field values),
  and keeps the trace only on failure.

## 9.7 Failure classification and recovery

**Rule-based suspicion** (`pipeline.py`, verbatim). This runs in stage 9 and is not a verdict:

```python
def suspected_cause(failure: ScriptCaseResult, signals: list[str]) -> FailureClassification:
    """Rule-based first classification of a failed script; AI recovery confirms or overrides it."""
    text = " ".join(signals)
    if "could not be reached" in text:
        return FailureClassification.ENVIRONMENT
    if any(s in text for s in ("timed out waiting for an element", "not in the page's accessibility tree",
                               "matched more than one element")):
        return FailureClassification.LOCATOR_CHANGE
    if "did not appear" in text or "closed unexpectedly" in text:
        return FailureClassification.BROWSER_STATE
    if failure.status == ScriptRunStatus.FAILED:
        return FailureClassification.APPLICATION_DEFECT
    return FailureClassification.UNKNOWN
```

The signals come from `analysis/failure_analyzer.py::rule_signals`:

- a Playwright timeout waiting for a locator;
- a strict mode violation, or "element(s) not found";
- `AssertionError`, or `net::ERR_*`/`ECONNREFUSED`;
- a missing dialog, or a closed page;
- a targeted accessible name absent from the ARIA snapshot;
- `alert` texts, or page errors in the browser log.

**AI analysis** (`FailureAnalyzer.analyze`):

- It uses `browser_use.llm.resolve_model(llm)` and a Pydantic AI `Agent(output_type=FailureAnalysis,
  instructions=ANALYST_RULES, retries=2)`.
- The prompt is the evidence (`render_prompt`), plus the failure screenshot as `BinaryContent`.
- The timeout is `ZTR_STEP_TIMEOUT_S`.
- `automation_issue` is forced to `classification in AUTOMATION_ISSUES`. `suggested_correction` is cleared for
  non-automation causes.

The key analyst rules:

- never propose changing, weakening or removing an expected result or assertion;
- an application that behaves differently from the expected result is an `application_defect`, even if the
  script could be made to pass.

**Recovery decision table** (`recovery/ai_recovery.py::_attempt`). There are at most
`min(ZTR_MAX_RECOVERY_ATTEMPTS, 2)` attempts.

| AI agent re-execution (with the investigation brief) | Further condition | Outcome |
|---|---|---|
| exception, or `ERROR` | | no decision; next attempt (else NEEDS_REVIEW) |
| not PASSED | the focus step's expected result is not met, or the analysis says `application_defect` | **FAILED** (application defect); the script is unchanged |
| not PASSED | otherwise | **NEEDS_REVIEW**; the script is unchanged |
| PASSED | the generated version has no step that differs (only constants differ) | the new version is withdrawn and treated as UNCHANGED |
| PASSED | UNCHANGED, and the re-run passes | NEEDS_REVIEW, classified `timing` (intermittent) |
| PASSED | UNCHANGED, and the re-run fails | NEEDS_REVIEW (test data, environment or browser state) |
| PASSED | generation not GENERATED | NEEDS_REVIEW |
| PASSED | the new version's expected results differ from the plan, or it lost an assertion the previous version had (`_weakened`) | version withdrawn; NEEDS_REVIEW |
| PASSED | the corrected script run (`require_approval=False`) is not PASSED | version withdrawn; BLOCKED gives NEEDS_REVIEW, otherwise the next attempt uses this failure |
| PASSED | passed, but not every planned expected result was both asserted and passed (`_validated`) | NEEDS_REVIEW (version kept) |
| PASSED | passed and validated, but not approved (review_required with auto-approve, or auto-approve off) | NEEDS_REVIEW, with an `approve` hint |
| PASSED | passed, validated and approved | **RECOVERED** |

All the evidence is persisted per attempt: `attempt.json`, `evidence.json`, `analysis_prompt.md` and
`script.diff`. The original failure's artifacts are copied to `original_failure/` first.

## 9.8 Redaction and secret handling

**`Redactor`** (`redaction.py`, verbatim core):

```python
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
```

Where secrets are protected:

| Layer | Mechanism |
|---|---|
| Models | `TestDataValue.value` is `SecretStr` and serializes as `****` when sensitive |
| Prompts | The agent sees `<secret:key>` and types it with `type_secret('key')`; the values go to browser-use `sensitive_data` |
| `execution.json`, `locators.json`, logs, `error.log`, recovery evidence | `Redactor.data()` / `.text()` |
| DOM snapshots and failure DOMs | Field values are never read (`value_present` flag only); `sanitize.strip_field_values` on ARIA snapshots; `sanitize_url` redacts sensitive query parameters |
| Locator candidates | Dropped if they contain a secret or a sensitive URL parameter |
| Generated scripts | Secrets are never written (`TEST_DATA` default `None`, read from the environment); the generation is rejected if a secret value appears |
| `config` command | `*key*`/`*secret*` fields are printed as `****` |

## 9.9 Pipeline bookkeeping

- `_stage()` is a context manager. It marks a stage RUNNING, then COMPLETED, unless it was set to
  FAILED/SKIPPED. Any exception marks it ERROR. It saves `status.json` before and after the stage.
- `_Exit(status, reason, skipped)` ends a test case early. The remaining PENDING stages become SKIPPED, with the
  reason.
- `_finish()` writes the `final_result` stage, appends the `HistoryEntry` and rewrites the Excel sheet.
- Preservation checks:
  - every `*.py` under `generated_scripts` is hashed before the run and compared after it (`script_versions`);
  - every plan file is hashed when read and compared at the end (`plan_unchanged`). A difference becomes a warning.
- `_expected_outcomes()` builds the Excel/terminal rows:
  - one row per agent check;
  - an extra "The step is performed as written in the plan" row when a step failed for a reason that is not one
    of its checks;
  - `EXPECTED` rows for case-level results.
