# Zero Touch Regression Engine

A standalone, terminal-only engine that takes JSON test plans produced by
Zero Touch, runs them against a web application using an AI browser agent
(Browser Use) and Playwright, and writes JSON execution reports.

It is fully independent of the Zero Touch application: it does not import,
call, or modify the Zero Touch frontend or backend. The only contract between
the two is the JSON test plan (input) and the JSON execution report (output).

> Status: every module is implemented and connected. The complete workflow
> runs with one command:
>
> ```powershell
> python main.py --plan test_plans/sample_login_plan.json
> ```
>
> The stages can also be run on their own: `execute` (AI browser agent, DOM
> capture, locators, script generation), `generate`, `run-scripts`
> (Playwright execution) and `recover` (failure analysis and self-healing).

## How it works

```
JSON test plan
   │
   ▼
Test plan reader ──► Test plan validator
                          │
                          ▼  (per test case)
                 AI browser agent (Browser Use + LLM)
                          │
                          ▼
                     DOM capture ──► Locator identification
                                           │
                                           ▼
                              Playwright script generation
                                           │
                                           ▼
                                   Script execution
                                     │         │
                                  passed     failed
                                     │         ▼
                                     │   Failure analysis ──► AI recovery
                                     │         │                  │
                                     ▼         ▼                  ▼
                                        Reporting ──► JSON report
```

The AI agent explores each test case once; the result is a plain Playwright
script that can be re-run cheaply and deterministically with `run-scripts`. The AI is
only brought back in when a run fails in a way that looks recoverable.

## Project structure

```
Zero_Touch_Regression/
├── main.py                       # CLI entry point
├── requirements.txt
├── .env.example                  # Configuration template
├── test_plans/
│   └── sample_login_plan.json    # Example test plan
├── output/                       # Generated at runtime (git-ignored)
│   ├── runs/<run_id>/<case>/     # execution.json, locators.json, dom/, screenshots/
│   ├── generated_scripts/        # index.json, <plan>/<case>/manifest.json + versioned scripts
│   ├── script_runs/<run_id>/<plan>/<case>/  # execution.log, result.json, junit.xml, failure screenshot, trace
│   └── reports/                  # playwright_<run_id>_<plan>.json
└── regression_engine/
    ├── config.py                 # Settings from .env / environment
    ├── models.py                 # Pydantic data contracts (plan, locators, report)
    ├── redaction.py              # Removes secret values from stored data
    ├── utils.py                  # Time, file-name and atomic JSON helpers
    ├── pipeline.py               # Main execution controller: connects all modules
    ├── history.py                # Execution history (append-only JSON lines)
    ├── test_plan/
    │   ├── reader.py             # Test plan discovery, JSON loading
    │   ├── normalizer.py         # Zero Touch JSON -> internal TestPlan
    │   ├── test_data.py          # Test data + environment variable secrets
    │   ├── validator.py          # Missing / ambiguous information checks
    │   ├── selection.py          # Single test case, tag or full suite selection
    │   └── agent_task.py         # Agent-ready instructions per test case
    ├── agent/
    │   ├── llm_provider.py       # Configurable LLM provider factory
    │   ├── browser_session.py    # Playwright-controlled browser session
    │   ├── prompts.py            # Agent rules, step tasks, StepReport schema
    │   ├── recorder.py           # Live execution record (execution.json)
    │   └── browser_agent.py      # AI browser agent (Browser Use)
    ├── dom/
    │   ├── recorder.js           # In-page interaction recorder / element describer
    │   ├── capture.py            # Recorder install, verification, DOM snapshots
    │   ├── interactions.py       # Raw events -> step interaction sequence
    │   └── sanitize.py           # URL, ARIA and secret scrubbing
    ├── locators/
    │   ├── identifier.py         # Locator candidates and ranking
    │   ├── store.py              # locators.json (elements + steps)
    │   └── manager.py            # Per-step capture during AI execution
    ├── codegen/
    │   ├── script_generator.py   # Eligibility, orchestration, safety checks
    │   ├── evidence.py           # Plan + execution.json + locators.json + DOM, per step
    │   ├── steps.py              # Actions, waits, dialogs, popups per step
    │   ├── assertions.py         # Assertions from expected results, grounded in the DOM
    │   ├── values.py             # Test data and secrets as environment references
    │   ├── render.py             # Script template and runtime
    │   └── registry.py           # Versions, manifest.json, index.json
    ├── execution/
    │   ├── runner.py             # Playwright execution engine (one process per test case)
    │   ├── catalog.py            # Approved, unmodified, current script per test case
    │   ├── process.py            # Isolated pytest process, time limit, log capture
    │   └── results.py            # Step results, assertion failures, PASSED/FAILED/BLOCKED/ERROR
    ├── analysis/
    │   └── failure_analyzer.py   # Failure analysis
    ├── recovery/
    │   └── ai_recovery.py        # AI recovery (self-healing)
    └── reporting/
        └── reporter.py           # JSON reports + terminal summary
```

## Modules

| Module | Responsibility |
|---|---|
| `test_plan/reader.py` | Find plans (file, name in `test_plans/`, or directory), parse JSON and return normalized `TestPlan`s. Plans are read-only. |
| `test_plan/normalizer.py` | Map Zero Touch keys (any casing, common aliases) onto the internal model; unknown fields are kept in `metadata`. |
| `test_plan/test_data.py` | Flatten test data, resolve `${ENV_VAR}` references and `ZTR_TESTDATA_<KEY>` overrides, flag sensitive keys. |
| `test_plan/validator.py` | Report missing information (errors) and ambiguous information (warnings) before a browser starts. |
| `test_plan/selection.py` | Choose a full suite, specific test case IDs, or tagged test cases. |
| `test_plan/agent_task.py` | Render one test case as AI agent instructions, with secrets passed separately from the prompt. |
| `agent/llm_provider.py` | Build the LLM client from config, so the provider can be switched without code changes. |
| `agent/browser_session.py` | Launch Chromium with Playwright (fresh temporary profile, fixed viewport, timeouts), expose a local CDP endpoint for the agent, observe navigations, popups, dialogs and errors, take screenshots. |
| `agent/prompts.py` | The agent's execution rules, how to operate each kind of UI element, per-step task text and the `StepReport` result schema. |
| `agent/recorder.py` | Keep the per-step status and rewrite `execution.json` after every change; scrub secrets. |
| `agent/browser_agent.py` | Execute a test case step by step with a Browser Use agent attached to the controlled session; verify expected results; record actions, elements, actual results and screenshots. |
| `dom/recorder.js` | Injected into every page and frame before the application's scripts. Observes the agent's clicks, typing, changes, named key presses and form submissions, and describes the element at that moment (role, accessible name, label, placeholder, test ID, stable attributes, CSS/XPath, in-page match counts). Never reads field values. |
| `dom/capture.py` | Install the recorder and its Playwright binding, describe elements the agent only inspected, verify locator candidates with Playwright against the live page, write DOM snapshots. |
| `dom/interactions.py` | Group raw events into a step's interaction sequence (`fill`, `select`, `check`/`uncheck`, `click`, `press`, `submit`, `verify`). |
| `dom/sanitize.py` | Remove credentials/tokens from URLs, typed values from ARIA snapshots, and test data secrets from everything stored. |
| `locators/identifier.py` | Build Playwright locator candidates and rank them (role > label > placeholder > test ID > CSS > XPath; unique and stable first). |
| `locators/store.py` | Register each element once (E1, E2, ...) and write `locators.json`. |
| `locators/manager.py` | After every step: collect interactions, build/verify locators, associate them with the step, snapshot the DOM. |
| `codegen/script_generator.py` | Generate a script only for passed executions of the current plan; require assertions derived from the plan; compile and secret checks; versioning. |
| `codegen/evidence.py` | Align the plan's steps with their execution record, locator record and DOM snapshots. |
| `codegen/steps.py` | Turn observed interactions into actions (filtered and checked against the plan's action), with dialog/new-tab handlers and navigation waits. |
| `codegen/assertions.py` | Turn each original expected result into assertions on what the page showed when the agent judged it met; flag what cannot be asserted. |
| `codegen/values.py` | Input values from the plan's step values; non-sensitive test data overridable, secrets from environment variables only. |
| `codegen/render.py` | The standalone script: step functions, step table with the original expected results, runtime (JSON results, failure screenshots). |
| `codegen/registry.py` | Never-overwritten script versions per test case, `manifest.json` history and `index.json`. |
| `execution/runner.py` | Execute each test case's approved script with pytest in its own process; compare with the AI execution it came from; record the first execution of each script version. Does not use the AI agent and never modifies scripts. |
| `execution/catalog.py` | Pick the latest script version and block it if it is not approved, was edited after generation, is stale against the plan, or lacks sensitive test data. |
| `execution/process.py` | Private pytest configuration, no plugin autoloading, time limit that kills the process tree (browser included), log file. |
| `execution/results.py` | Read the script's JSON results and pytest's JUnit XML; build step results and assertion failures; classify the test case. |
| `analysis/failure_analyzer.py` | Collect the evidence of a failed script (error, screenshot, page state, the plan's expected results, step code, locators) and have the configured LLM classify the cause. |
| `recovery/ai_recovery.py` | Confirm the cause by re-executing the test case with the same browser agent; for automation issues generate, save and validate a corrected script version (at most two attempts). |
| `reporting/reporter.py` | Write reports as JSON to `output/reports/` and print terminal summaries. |

Shared pieces:

- `models.py` defines the JSON contracts (test plan in, execution report out)
  and the intermediate objects passed between modules.
- `config.py` loads all settings from `.env` / environment variables.
- `pipeline.py` is the main execution controller: it connects the modules in the order shown above
  (see [Complete workflow](#complete-workflow-run---plan)); `history.py` keeps the execution history.

## Setup

Requires Python 3.11+.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
Copy-Item .env.example .env   # then edit .env
```

## Configuration

All settings live in `.env` (see `.env.example`). The LLM provider is chosen with:

```
ZTR_LLM_PROVIDER=browser_use   # browser_use | openai | anthropic | google | azure_openai | ollama
ZTR_LLM_MODEL=bu-4.0           # Browser Use's own model: bu-4.0 | bu-4.0-mini | bu-4.0-pro | bu-fast
BROWSER_USE_API_KEY=bu_...
```

`browser_use` (the default, as in the Zero Touch product) uses Browser Use's
models on the Browser Use gateway; the key and model are checked with a free
request before any browser starts. The browser itself always runs locally,
so internal applications stay reachable. `bu-2-0` belongs to browser-use 0.x
and is not served to browser-use 1.0. Set `ANONYMIZED_TELEMETRY=false` to
keep browser-use's telemetry (which includes visited URLs) off.
Only the API key for the selected provider is needed. Use a capable model with
vision and reliable tool use; the agent writes small Python snippets that drive
the browser. Execution limits (`ZTR_MAX_AGENT_STEPS`, `ZTR_STEP_TIMEOUT_S`,
`ZTR_TEST_CASE_TIMEOUT_S`, `ZTR_CONTINUE_ON_FAILURE`) are described in `.env.example`.
Failure analysis and self-healing use the same LLM (`ZTR_AUTO_RECOVERY`,
`ZTR_MAX_RECOVERY_ATTEMPTS`, at most 2).

## Usage

`PLAN` can be a file path, a file name inside `test_plans/` (with or without
`.json`), or a directory. Omit it to use every plan in `test_plans/`.

```powershell
python main.py --plan test_plans/sample_login_plan.json   # the complete workflow (same as: run)
python main.py --plan sample_login_plan --case TC-LOGIN-001  # one test case
python main.py --plan test_plans                          # the whole suite (every plan in the directory)
python main.py history sample_login_plan                  # execution history per test case
python main.py excel                                      # Excel result sheet of the latest run (also mid-run)
python main.py validate                                   # every plan in test_plans/
python main.py validate sample_login_plan                 # one plan
python main.py inspect sample_login_plan                  # parsed plan, secrets masked
python main.py inspect --format json                      # normalized JSON
python main.py inspect --case TC-LOGIN-001 --format prompt  # what the AI agent will receive
python main.py execute sample_login_plan --case TC-LOGIN-001  # AI agent executes one test case
python main.py execute --tag smoke --headed               # tagged test cases, visible browser
python main.py execute sample_login_plan --no-scripts     # AI execution only, no script generation
python main.py generate sample_login_plan                 # scripts from the latest execution of each case
python main.py generate --run 20261210-101500-ab12        # scripts from a specific run
python main.py run --tag smoke                            # tagged test cases
python main.py run sample_login_plan --headed --app-url https://staging.example.com
python main.py run sample_login_plan --no-recover         # no AI recovery of failed scripts
python main.py --plan test_plans/DeepAI.txt --ai-only     # text plan; AI judges each expected result, no scripts
python main.py run-scripts sample_login_plan              # approved Playwright scripts, no AI (alias: rerun) + Excel
python main.py run-scripts --case TC-LOGIN-001 --headed --browser firefox
python main.py run-scripts sample_login_plan --app-url https://staging.example.com
python main.py run-scripts sample_login_plan --recover    # also self-heal failures with the AI model (opt-in)
python main.py recover sample_login_plan --case TC-LOGIN-001  # analyse and self-heal the latest failures
python main.py approve sample_login_plan --case TC-LOGIN-001 --note "assertions reviewed"
python main.py config
python -m pytest                                          # unit tests
```

`--case` and `--tag` can be repeated. `execute`, `generate`, `run-scripts`,
`recover` and `approve` validate first and refuse to start if there are
errors; `run` validates each plan as its second stage and blocks the test
cases of an invalid plan.

## Complete workflow (`run`, `--plan`)

`python main.py --plan PLAN` (or `python main.py run PLAN`) is the main
execution controller (`regression_engine/pipeline.py`). It needs the
configured LLM and runs, for every selected test case of every plan:

| # | Stage | What happens | Ends the test case when |
|---|---|---|---|
| 1 | `plan_reading` | The plan is read and copied byte for byte into the run folder; its hash is kept. | the file cannot be read (other plans go on) |
| 2 | `plan_validation` | The plan is validated. | invalid: every test case is BLOCKED |
| 3 | `ai_execution` | The AI browser agent executes the test case as written. | an expected result is not met (FAILED) or the agent errors (ERROR) |
| 4 | `dom_capture` | Page state after every step (done during 3; no input values). | |
| 5 | `locator_identification` | Ranked, verified locators per element (done during 3). | |
| 6 | `script_generation` | A Playwright script from the passed AI execution: a new version, or unchanged. | no script can be generated (NEEDS_REVIEW) |
| 7 | `script_validation` | Approved, unmodified, up to date with the plan, test data available, compiles. | awaiting approval etc. (BLOCKED) or invalid (ERROR) |
| 8 | `playwright_execution` | The script on its own with pytest, in its own process and browser. | PASSED, or BLOCKED (application unreachable) |
| 9 | `failure_classification` | Rule-based suspected cause from the error and page state (not a verdict). | |
| 10 | `ai_recovery` | Failure analysis and self-healing with the same LLM and agent (see below). | always: RECOVERED, FAILED or NEEDS_REVIEW |
| 11 | `final_result` | The test case's final status, history entry and reports. | |

Each stage is recorded with status (COMPLETED, FAILED, SKIPPED, ERROR),
start and end time, a summary, details and artifact paths. Stages that do
not apply are SKIPPED with the reason (for example, no recovery for a
passed script). With `--no-recover` (or `ZTR_AUTO_RECOVERY=false`) a failed
script ends FAILED or ERROR after stage 9.

**Final status per test case.**

| Status | Meaning |
|---|---|
| PASSED | The generated script passed and validated every expected result. |
| RECOVERED | The script failed for an automation reason; a validated corrected version passed. |
| FAILED | An expected result is not met (in the AI execution, or a script failure confirmed as an application defect). |
| NEEDS_REVIEW | No trustworthy verdict: no script, cause not confirmed, correction not validated. |
| BLOCKED | Not run: invalid plan, script awaiting approval, test data missing, application unreachable. |
| ERROR | The execution could not complete (agent error, script error without recovery, unexpected crash). |

**Errors.** Each test case runs inside its own error boundary: an
unexpected exception marks that test case ERROR, names the stage, saves the
redacted traceback (`error.log`) and the suite continues with the next test
case. A plan whose reports cannot be written is recorded with its error and
the other plans still run.

**Preservation.** Plan files are only read: each one is copied into the run
folder and re-hashed at the end (`plan_unchanged`). Script versions are
never overwritten; every existing script file is hashed before the run and
checked afterwards (`script_versions` in the report).

**Status and history.** `output/pipeline/<run_id>/status.json` is rewritten
after every stage with each test case's status and current stage.
`output/history/executions.jsonl` gets one line per test case per run
(status, reason, previous status, AI and Playwright status, script version,
recovery status, classification); `python main.py history [PLAN] [--case ID]`
prints it, and the final report shows the previous status of each test case.

**Excel result sheet.** `output/reports/regression_<run_id>.xlsx` is
rewritten after every finished test case, so it can be opened at any time:

| Sheet | One row per | Columns |
|---|---|---|
| Summary | test case | Result (PASS / FAIL, or NEEDS_REVIEW, BLOCKED, ERROR), status, reason, duration, previous status, expected results met |
| Results | expected result | step, expected result, actual result, PASS / FAIL / NOT VERIFIED, step duration, test case result |
| Run | — | run id, dates, model, plans, totals, pass rate |

RECOVERED counts as PASS. A step that failed for a reason other than one of
its expected results gets its own FAIL row with that reason. While the sheet
is open in Excel it cannot be rewritten: it is updated after the next test
case, or at the end saved as `regression_<run_id>_<time>.xlsx`.
`python main.py excel [FILE]` writes the sheet from a `regression_*.json` or
a `status.json` (default: the most recent run, finished or in progress), or
from a `playwright_*.json`.

**Script-only regression (no AI).** The AI model is needed once per test
case, to execute it and generate its script. After that, `python main.py
run-scripts PLAN` runs the approved scripts with plain Playwright and pytest
and writes `output/reports/playwright_<run_id>.xlsx` (same sheets). Self-healing
with the AI model is opt-in (`--recover`). In that sheet an expected result the
script has no assertion for (for example "response time is recorded") is
NOT AUTOMATED, never PASS; after a failed assertion the remaining expected
results of the step are NOT VERIFIED and later steps NOT RUN.

```
output/pipeline/<run_id>/status.json                live status
output/pipeline/<run_id>/plans/01_<plan>.json       the plans as executed
output/pipeline/<run_id>/<plan>/<case>/error.log    traceback of an unexpected error
output/runs/<run_id>/<case>/                        AI execution, DOM snapshots, locators
output/generated_scripts/<plan>/<case>/             script versions and manifest.json
output/script_runs/<run_id>/<plan>/<case>/          Playwright execution artifacts
output/recovery/rec-<run_id>/<plan>/<case>/         recovery evidence and attempts
output/history/executions.jsonl                     execution history
output/reports/regression_<run_id>.json             final execution report
output/reports/regression_<run_id>.xlsx             Excel result sheet (PASS/FAIL, expected vs actual)
output/reports/playwright_<run_id>.xlsx             Excel result sheet of a script-only run (run-scripts)
output/reports/playwright_<run_id>_<plan>.json      Playwright execution report per plan
output/reports/recovery_rec-<run_id>_<plan>.json    recovery report per plan (when a script failed)
```

Exit code 0 means every selected test case is PASSED or RECOVERED.

## AI browser execution (`execute`)

For each selected test case:

1. Playwright launches Chromium with a fresh temporary profile (no cookies or
   history carried between test cases), a fixed viewport and the configured
   timeouts, and opens the application URL.
2. A Browser Use agent attaches to that tab over a local CDP endpoint. It may
   only navigate to the application's host (plus `ZTR_ALLOWED_DOMAINS`). Its
   instructions contain the test case outline, strict rules (execute only the
   given step, never invent steps, data or test cases, do not work around
   defects) and how to operate buttons, inputs, dropdowns, checkboxes, radio
   buttons, links, forms, modals, JavaScript dialogs and new tabs.
3. Each step is a separate agent task with its own turn and time limits. The
   agent reads the page (accessibility tree, DOM, screenshots), performs the
   step, verifies the step's expected result and returns a structured report:
   status, actions performed, elements used, actual result and verdict.
4. Structured `navigate` steps are executed directly by Playwright, and
   `assert_url` / `assert_text` results are cross-checked by Playwright.
5. After each step the engine waits for the page to settle and records the
   URL, title, browser events (navigations, popups, dialogs, console and page
   errors, HTTP errors) and a screenshot (plus a full-page one on failure).
6. Elements the agent used are captured with their locators (see
   [DOM capture and locators](#dom-capture-and-locators)).
7. When all steps pass, the case-level expected results are verified.

A failed step stops the test case and marks the remaining steps `skipped`
(unless `ZTR_CONTINUE_ON_FAILURE=true`); errors such as timeouts or an
unreachable application always stop it. Secrets are typed by the agent with
`type_secret` and never appear in prompts, logs, or records.

Every test case gets `output/runs/<run_id>/<test_case_id>/`:

```
execution.json        # rewritten after every step: status of every step (pending/running/passed/
                      # failed/skipped/error), actions, elements, expected vs actual, events, timings
locators.json         # elements used, ranked locators, interaction sequence per step
dom/                  # 01_S1.json ... one DOM snapshot per step
screenshots/          # 00_start.png, 01_S1.png ... NN_<step>_failure_full.png, 99_expected_results.png
agent_workspace/      # Browser Use workspace for the run
```

## DOM capture and locators

The agent's own description of what it touched is not reliable enough to
generate scripts from, so element capture is independent of it. Playwright
injects `dom/recorder.js` into every page before the application's scripts
run. When the agent clicks, types, changes a value, presses a named key
(Enter, Escape, Tab, arrows, ...) or submits a form, the recorder describes
the element at that moment, before a navigation can remove it, and reports
it to the engine. Elements the agent only inspected (verification steps)
are described from the selector the agent reported.

After each step the engine:

1. groups the step's events into interactions, e.g. a click plus typing in
   a field is one `fill`, a click on a checkbox is `check`;
2. builds locator candidates for each element, in priority order:
   `get_by_role` (role + accessible name) > `get_by_label` >
   `get_by_placeholder` > `get_by_test_id` (`data-testid`) > CSS (stable
   ID, other test-ID attributes, `name`, `aria-label`, `href`, stable
   classes, then a position-based path) > XPath (last resort);
3. verifies every candidate with Playwright against the live page and keeps
   only those that resolve to that element, with their match count; for
   elements gone after the step (e.g. a button that navigated away) the
   in-page counts taken at interaction time are used (`verified_by`);
4. ranks candidates: unique before non-unique, stable before unstable
   (generated IDs, position-based paths, names with changing numbers), then
   by priority. The first unique, stable one is `recommended`; if there is
   none the element gets `needs_review: true`;
5. writes `locators.json` and the step's DOM snapshot (`dom/NN_<step>.json`):
   visible interactive elements and headings plus Playwright's ARIA snapshot.

`locators.json` (`LocatorMap` in `models.py`) is the input for the Playwright
script generator:

```json
{
  "schema_version": "1.0",
  "test_case_id": "TC-DEMO-001",
  "locator_priority": ["role", "label", "placeholder", "test_id", "css", "xpath"],
  "steps": [
    {
      "step_id": "S2", "order": 2, "description": "Enter the username", "action": "fill",
      "target": "Username field", "value_template": "{{username}}", "status": "passed",
      "url_before": "http://127.0.0.1:8765/login.html", "dom_snapshot": "dom/02_S2.json",
      "interactions": [
        { "sequence": 1, "action": "fill", "element_ref": "E1", "events": ["input"],
          "details": { "value_present": true }, "trusted": true, "source": "recorded" }
      ]
    }
  ],
  "elements": {
    "E1": {
      "descriptor": { "tag": "input", "type": "text", "role": "textbox", "accessible_name": "Username",
                      "label": "Username", "placeholder": "Enter username", "id": "username", "name": "username" },
      "recommended": {
        "strategy": "role", "args": { "role": "textbox", "name": "Username", "exact": true },
        "playwright_python": "page.get_by_role(\"textbox\", name=\"Username\", exact=True)",
        "playwright_js": "page.getByRole(\"textbox\", { name: \"Username\", exact: true })",
        "match_count": 1, "unique": true, "verified_by": "playwright", "stable": true, "rank": 1
      },
      "locators": ["... all candidates, ranked ..."],
      "needs_review": false,
      "used_in_steps": ["S2"]
    }
  }
}
```

`StepResult.element_refs` and `StepResult.dom_snapshot` in `execution.json`
link each executed step to the same element references.

What is never captured:

- field values: the recorder reports only whether a field has a value
  (`value_present`); the selected option of a dropdown and the checked state
  are kept, except for fields that look sensitive;
- passwords and other secrets: password, OTP and card fields are flagged
  `sensitive` and only their label/name are stored; every test data secret
  is removed from all stored text, and locator candidates containing one
  are discarded;
- authentication tokens: query parameters and fragments such as `token`,
  `code`, `session`, `key`, `sig` are replaced with `REDACTED` in URLs, and
  CSS candidates containing them are discarded;
- typed text in the ARIA snapshot (text box contents are stripped), page
  HTML, cookies and storage;
- input values in step records: steps keep the plan's `value_template`
  (`{{password}}`), never the value that was typed.

`ZTR_DOM_SNAPSHOTS=false` turns off the per-step DOM snapshots (locators are
always captured); `ZTR_DOM_MAX_ELEMENTS` caps the elements per snapshot.

## Playwright script generation (`generate`)

`execute` generates a script for every test case that passed (disable with
`--no-scripts`); `generate` does the same from earlier runs, by default the
most recent execution of each selected test case.

**Inputs.** The original test plan (step order, descriptions, step values
with their `{{placeholders}}`, expected results, preconditions), the AI
execution record `execution.json` (statuses, browser events, the agent's
reported actions and code), `locators.json` (observed interactions and
ranked locators) and the per-step DOM snapshots.

**No script is generated when**

- the test case did not pass during AI execution, or any step did not pass;
- the test case changed in the plan since that execution (plan fingerprint);
- a step's planned action was not observed in the browser (e.g. a `fill`
  step without a fill), a typed value cannot be traced to the plan's test
  data, an element has no usable locator or is inside an iframe, or the
  step involves a prompt dialog;
- no assertion can be derived from the plan's expected results or assert
  steps: a script that only replays actions is not a test.

**Actions are not a blind replay.** They come from what the recorder
observed, not from the agent's code: interactions during verification steps
are dropped, focus clicks before typing and repeated identical inputs are
removed, and the plan's action must be among what remains. Input values come
from the plan's step value (`fill(value('{{username}}'))`), never from the
browser. Each element uses its recommended locator, with one structurally
different fallback chained with `.or_()`.

**Waits and navigation.** Playwright auto-waits for elements and assertions
(timeout `ZTR_TIMEOUT_MS`, default from `ZTR_DEFAULT_TIMEOUT_MS`). A step that
changed pages gets a URL assertion that waits for the new page, then a load
wait. JavaScript dialogs become `with t.dialog(accept=..., message=...)`
around the action that opened them (and fail the step if no dialog appears);
tabs opened by the application become `with t.popup()`.

**Assertions from the original expected results.** Each expected result
becomes assertions only on what the DOM snapshot shows was on the page when
the agent judged it met, with the expected result as the failure message:

| Expected result | Generated assertion |
|---|---|
| The Profile settings page is displayed | URL is `/profile.html`; heading "Profile settings" visible |
| Germany is selected | the Country dropdown's selected option is "Germany" |
| The checkbox is checked | the checkbox the step used is checked |
| Pro is selected and Basic is not | radio "Pro" checked, radio "Basic" not checked |
| The dialog closes and 'Profile saved' is shown | dialog "Confirm changes" hidden; status contains "Profile saved" |

Steps also get assertions that the action took effect (field value, selected
option, checked state; for secrets only that the field is not empty), and
`assert_text` / `assert_url` / `assert_visible` steps become the matching
Playwright assertions. An expected result that cannot be grounded is kept
in the script as a `# REVIEW:` comment and the script is marked
`review_required`. Every expected result is preserved verbatim in the
script's step table and in its JSON results.

**Sensitive data.** Secrets are never written to scripts: sensitive test
data is read from its environment variable (`${DEMO_PASSWORD}` stays
`DEMO_PASSWORD`, plain-text secrets in the plan become
`ZTR_TESTDATA_<KEY>`); the script refuses to start if one is missing.
Non-sensitive test data is embedded with the plan's value and can be
overridden with `ZTR_TESTDATA_<KEY>`. Every script is checked for secret
values before it is saved.

**Storage and versions.**

```
output/generated_scripts/
  index.json                              # plan/test case -> latest script
  DEMO-SELFTEST/TC-DEMO-001/
    manifest.json                         # every version: source run, plan fingerprint,
                                          # assertion counts, expected result coverage, warnings
    test_tc_demo_001_v001.py
    test_tc_demo_001_v002.py
```

Versions are never overwritten. Regenerating an unchanged script does not
create a version; the run is added to `confirmed_by_runs` instead. The test
case ID, version, source run and plan fingerprint are also in each script's
docstring and `SCRIPT` metadata.

**Running a script** needs only Playwright (no engine, no LLM):

```powershell
$env:DEMO_PASSWORD = "..."
python output/generated_scripts/DEMO-SELFTEST/TC-DEMO-001/test_tc_demo_001_v001.py --result result.json
pytest output/generated_scripts/DEMO-SELFTEST/TC-DEMO-001/test_tc_demo_001_v001.py
```

Options: `--headed`, `--browser chromium|firefox|webkit`, `--result FILE`,
`--artifacts DIR`; `ZTR_APP_URL` points the script at another environment
(URL assertions ignore the host). Steps run in plan order, the first failure
stops the run with a full-page screenshot, and the JSON result lists every
step with its status, duration, error and original expected results. Exit
code 0 means passed. With `ZTR_TRACE=true` a Playwright trace of a failed run
is kept as `trace.zip`.

## Playwright execution (`run-scripts`)

Executes the generated scripts of the selected test cases with the pytest
test runner, without the AI agent (the engine does not even import it).
Test cases come from the plan; each one runs independently: its own pytest
process, its own browser, its own artifact folder and a time limit
(`ZTR_SCRIPT_TIMEOUT_S`) after which the process and its browser are killed.

**Which script runs.** The latest version in the test case's `manifest.json`,
and only if all of these hold, otherwise the test case is BLOCKED with the
reason (an older version is never run instead):

- it is approved: automatically when the generator flagged nothing for review
  (`ZTR_SCRIPT_AUTO_APPROVE=true`, the default), otherwise with
  `python main.py approve PLAN --case ID` (recorded in the manifest with name,
  time and note);
- the file is exactly as generated (its hash is in the manifest), so hand
  edits are never executed; scripts are never modified by the engine;
- the test case has not changed in the plan since the script was generated;
- sensitive test data is available: from its environment variable, or from
  the plan's resolved test data, passed to the script process only;
- the application answers (preflight request, `ZTR_SCRIPT_PREFLIGHT`).

**Statuses.**

| Status | Meaning |
|---|---|
| PASSED | Every step and every assertion passed. |
| FAILED | An assertion failed: the application did not show an expected result from the plan. |
| BLOCKED | Not executed: no script, awaiting approval, script modified, plan changed, test data missing, application unreachable. |
| ERROR | Executed but could not complete: an action failed (element not found, navigation timeout), the browser did not start, the script crashed, timed out or produced no results. |

Steps are PASSED, FAILED, ERROR or NOT_RUN (after the first failure).

**Reproduction of the AI execution.** Every result is compared with the
passed AI execution the script was generated from, step by step (`ai_status`,
`ai_actual_result`, `ai_duration_ms` next to the script's own result). The
first execution of a script version is flagged `initial_execution` and
stored in the manifest as `first_execution`: it establishes whether the
script reproduces the AI execution on its own (`reproduction.reproduced`:
true for PASSED, false for FAILED/ERROR, null when BLOCKED). The latest run
is kept as `last_execution`. A script that fails stays as it is.

**What is recorded per test case.**

```
output/script_runs/<run_id>/<plan>/<case>/
  execution.log        everything pytest and the script printed
  result.json          the script's per-step results, browser console/page errors/failed requests
  junit.xml            pytest's result
  S4_failure.png       full-page screenshot of the failed step
  trace.zip            Playwright trace of a failed execution (ZTR_SCRIPT_TRACE)
output/reports/playwright_<run_id>_<plan>.json
```

The report (`ScriptRunReport` in `models.py`) has the environment (engine,
pytest, Playwright, Python, browser, timeouts), a summary (counts per status
and reproduced / not reproduced / not verified) and per test case: status and
reason, script path, version and hash, durations (wall clock and the
script's own), the pytest command and exit code, preconditions assumed,
per-step results with actual results, assertion failures (the plan's expected
results, the failed assertion's message and Playwright's expected/received
values and call log), screenshots, trace and log paths. Secret values are
removed from the log, result files and report.

For example, a wrong password makes TC-DEMO-001 fail at S4:

```
  [FAILED ] S4 Click the Sign in button (3.1s)
            Not met: The Profile settings page is displayed (Actual value: http://127.0.0.1:8765/login.html)
  [NOT_RUN] S5 Select the country (0.0s)
  ...
  => FAILED in 7.8s (script 5.4s)
  reason: assertion failed at S4: The Profile settings page is displayed
  reproduction: NOT reproduced (passed AI execution: run ai-demo)
```

Exit code 0 means every selected test case PASSED (or was RECOVERED, below).
Failed scripts go to failure analysis and self-healing unless `--no-recover`
is given or `ZTR_AUTO_RECOVERY=false`.

## Failure analysis and self-healing (`recover`)

```powershell
python main.py run-scripts PLAN                 # recovers FAILED / ERROR test cases automatically
python main.py recover PLAN [--case ID] [--report output/reports/playwright_<run>_<plan>.json]
```

`recover` works on the latest Playwright execution report of the plan (or
`--report`). It uses the **same LLM** as the AI browser agent (`ZTR_LLM_*`);
without a configured LLM recovery is skipped and the failures stay as
reported. Per FAILED or ERROR test case, at most two attempts
(`ZTR_MAX_RECOVERY_ATTEMPTS`, 1 or 2):

1. The failed execution's logs and artifacts are copied to
   `original_failure/` and never changed.
2. **Evidence**: the test case and failed step, the error and Playwright's
   call log, the failure screenshot, the page state at the failure (URL,
   title, ARIA snapshot, interactive elements; no input values), the plan's
   original expected results, the step's script code and its locators, plus
   deterministic signals (for example "the click timed out waiting for an
   element", "an alert is shown").
3. **AI analysis**: the LLM classifies the cause as `locator_change`,
   `timing`, `browser_state` (automation issues), `application_defect`,
   `test_data`, `environment` or `unknown`, with confidence, evidence and a
   suggested correction (only for automation issues). This is a hypothesis.
4. **Investigation**: the same browser agent executes the test case again,
   independently, with a brief about the failed step, and verifies every
   expected result itself. What it observes decides:
   - it also finds the expected result not met (or the analysis says
     application defect and the agent fails): **FAILED**, application defect;
     the script is not changed;
   - it cannot perform the step: **NEEDS_REVIEW**;
   - it passes: the failure is in the automation. A corrected script is
     generated from the agent's new execution (fresh verified locators, the
     plan's unchanged expected results) and saved as a **new version**.
5. **Validation**: the corrected version must keep every expected result of
   the plan and every assertion of the previous version, and is re-executed.
   It is **RECOVERED** only when it PASSES with every original expected result
   asserted and validated (and it is approved). A correction that fails is
   withdrawn (kept in the manifest, never executed) and its failure is the
   input of the second attempt. A regenerated script with no changed step is
   not a correction: the existing script is re-executed and the result goes to
   review (intermittent if it passes).

| Recovery status | Meaning |
|---|---|
| RECOVERED | A corrected script version passed and validated every original expected result. |
| FAILED | Application defect: the agent confirmed an expected result is not met. |
| NEEDS_REVIEW | No validated correction (cause not confirmed, intermittent, attempts exhausted, correction would weaken the test, awaiting approval). |

Expected results are never changed, failed assertions are never ignored, and
earlier versions are never overwritten: each corrected version records
`recovery` (recovery id, version replaced, failed run and step,
classification) in `manifest.json`.

```
output/recovery/<recovery_id>/<plan>/<case>/
  original_failure/artifacts/     copy of the failed execution (log, result, screenshot, page state, trace)
  original_failure/execution_result.json
  attempt_1/evidence.json         what was sent to the LLM (redacted)
  attempt_1/analysis_prompt.md
  attempt_1/script.diff           step code, previous version -> corrected version
  attempt_1/attempt.json
output/runs/<recovery_id>-a1/...  the agent's investigation run
output/script_runs/<recovery_id>-a1/...  the corrected script's validation run
output/reports/recovery_<recovery_id>_<plan>.json
```

The recovery report (`RecoveryReport` in `models.py`) has, per test case: the
original failure (step, error, assertion, expected results, screenshot,
preserved artifacts), the final classification, the AI analysis, the
suggested correction, the updated script (versions, changed steps, locator
before/after, diff), every attempt (signals, analysis, token usage,
investigation, decision, validation run) and the final status, reason,
validation execution and the expected results validated. Secret values are
removed. Exit code 0 means every recovered test case is RECOVERED.

### Self-test with the demo app

`tests/demo_app/` contains a small local web app (sign-in form, dropdown,
checkbox, radio buttons, modal, confirm dialog, links) and a plan for it. It
is for checking the engine, not a Zero Touch plan.

```powershell
python -m tests.demo_app.server          # terminal 1: serves http://127.0.0.1:8765
$env:DEMO_PASSWORD = "Secr3t!pass"       # terminal 2
python main.py --plan tests/demo_app/demo_plan.json --headed   # the complete workflow
python main.py execute tests/demo_app/demo_plan.json --headed  # or stage by stage
python main.py run-scripts tests/demo_app/demo_plan.json
```

`python -m pytest` runs the same test case end to end in a real browser through
Browser Use's agent loop, with the LLM replaced by a scripted model, plus
failure, action-limit, time-limit and unreachable-application scenarios,
checks the captured locators for every step, generates the Playwright
script and runs it on its own (passing, and failing with a wrong password),
and runs it through the execution engine: PASSED with reproduction, FAILED
with screenshot and trace, ERROR for a missing element and for the time
limit, and every BLOCKED case. The recovery tests run the script against
changed copies of the app: a renamed button (RECOVERED with a corrected v2),
a login that always fails (FAILED, application defect, script unchanged), a
wrong password in the environment (NEEDS_REVIEW, script unchanged) and an
agent that always errors (two attempts, then NEEDS_REVIEW). The controller
tests run the complete workflow: PASSED through all stages with history and
preservation checks, a failing script through classification and recovery,
an agent crash in one test case while the next one passes, an AI failure
(no script generated), and unreadable and invalid plans.

Exit codes: `0` all passed, `1` failures or invalid plan, `2` command not implemented yet.

## Test plan format

### Text plans (`.txt`, `.md`)

Zero Touch's text export is read as well (`regression_engine/test_plan/text_plan.py`),
verbatim, into the same model as a JSON plan:

| In the text | Becomes |
|---|---|
| `# <name>`, `OBJECTIVE:`, `BASE_URL:` | plan name, description, application URL |
| `\| **Test Plan ID** \| <id> \|` | plan id (else the file name) |
| `## GLOBAL PRECONDITIONS` | plan preconditions |
| `### TEST CASE <id>: <name>` | a test case; its `**Preconditions:**` and `**Expected Result (high level):**` bullets |
| `**STEP <n>: <title>**` with `**Steps:**` | step `S<n>`: the title and the numbered list as written |
| `**Validations:**` | the step's expected result |
| `**Failure Conditions:**`, `**On Failure:**`, `**Test Data:**`, other sections | kept in metadata |

`## ASSUMPTIONS & QUESTIONS FOR HUMAN` is kept and reported as a validation
warning (the engine does not answer them). A STEP that only compiles the
execution report ("... Summary Report") is not a browser action: it is not
executed, it is kept in the metadata and reported as a warning; the
engine's report covers it. Check what was read with
`python main.py inspect test_plans/<file>.txt`.

**`--ai-only`.** Some plans have expected results only an AI can judge, for
example the answers of a chatbot ("corrects the false premise"). A recorded
Playwright script cannot assert those, and the answers differ on every run,
so run such plans with `--ai-only`: the AI agent executes every step and
judges every expected result, and the run stops there (DOM capture and
locators included; no script, Playwright execution or recovery). The final
report lists, per test case, every expected result with the actual result,
met / not met and the step duration.

### JSON plans

Zero Touch test plans are the source of truth and are never modified. The
reader normalizes key casing (`testCases`, `test_cases` and `Test Cases` are
the same) and accepts common aliases, for example:

| Information | Accepted keys (first match wins) |
|---|---|
| Suite | `suite_id`/`plan_id`/`id`, `suite_name`/`plan_name`/`name`/`title`; may be nested under `test_suite`/`suite`/`test_plan` |
| Application URL | `application_url`, `app_url`, `base_url`, `url`, `target_url` (also inside `environment`/`application`); falls back to `ZTR_BASE_URL` |
| Test cases | `test_cases`, `cases`, `tests`, `scenarios`; or a top-level JSON list |
| Test case | `test_case_id`/`case_id`/`id`, `test_case_name`/`name`/`title` |
| Preconditions | `preconditions`, `prerequisites` (list or multi-line text), at plan and case level |
| Steps | `steps`, `test_steps`; each step is plain text or an object with `description`/`instruction`, `action`, `target`, `value`, `expected_result` |
| Test data | `test_data`, `data`, `variables`; an object (nested allowed) or a `[{name, value}]` list, at plan and case level |
| Expected results | `expected_results`/`expected_result`/`acceptance_criteria` per case, `expected_result`/`expected` per step |

The full alias lists are in `regression_engine/test_plan/normalizer.py`. Unrecognized
fields are preserved in `metadata`.

Example:

```json
{
  "plan_id": "TP-0001",
  "name": "Login smoke regression",
  "base_url": "https://example.com",
  "test_data": { "username": "demo_user" },
  "test_cases": [
    {
      "id": "TC-LOGIN-001",
      "title": "Valid user can log in",
      "steps": [
        { "id": "S1", "action": "navigate", "description": "Open the login page", "value": "/login" },
        { "id": "S2", "action": "fill", "description": "Enter the username",
          "target": "Username input field", "value": "{{username}}" }
      ]
    }
  ]
}
```

Structured actions are optional (free-text steps are executed by the AI agent):
`navigate`, `click`, `fill`, `select`, `hover`, `press`, `wait`,
`assert_visible`, `assert_text`, `assert_url`, plus aliases such as `type`,
`goto`, `verify_text`. `{{key}}` placeholders are filled from test data;
nested keys use dots (`{{users.admin.email}}`).

### Sensitive test data

Secrets do not need to be in the plan. Supply them through the environment or `.env`:

- **Override by key:** `ZTR_TESTDATA_<KEY>` replaces test data `<KEY>`, e.g.
  `ZTR_TESTDATA_PASSWORD`, or `ZTR_TESTDATA_USERS_ADMIN_PASSWORD` for `users.admin.password`.
- **Reference from the plan:** a value of `"${APP_PASSWORD}"` (in test data or a step value)
  is read from `APP_PASSWORD`.

Values from the environment, and keys that look like credentials (`password`,
`token`, `api_key`, `secret`, `otp`, `card_number`, ...), are treated as
sensitive: they are masked in `inspect` output and JSON, and the AI agent
only sees `<secret:key>`; the real value is passed to Browser Use
separately. The validator warns when a sensitive value is stored in plain
text in the plan and reports an error when a required variable is not set.

### Validation

Errors (block execution): missing or invalid application URL, no test cases,
test case without steps, duplicate test case or step IDs, empty step,
structured action missing its value, unknown `{{placeholder}}`, unset
environment variable.

Warnings (may confuse the agent): no expected results, very short or vague
step wording (`etc`, `as needed`, `TBD`, ...), action without a target
element, missing test case name, missing suite name, plain-text secrets.

## Execution report format

The final execution report of a complete run is
`output/reports/regression_<run_id>.json` (`RegressionReport` in
`regression_engine/models.py`):

- run id, start and end, duration, LLM, options (plan, test cases, tags,
  application URL, recovery) and environment;
- summary: plans, test cases, and counts per final status;
- per plan: source, hash, preserved copy, `plan_unchanged`, the reading and
  validation stages with validation issues, and the paths of the plan's
  Playwright and recovery reports;
- per test case: final status and reason, previous status, duration, every
  stage (status, times, summary, details, artifacts), the AI execution
  record and locators file, script and version, Playwright status and
  artifacts, failure classification and who made it (`rules` or
  `ai_recovery`), recovery status and corrected version, and the traceback
  file of an unexpected error;
- `script_versions`: how many existing script files were checked and
  whether all were preserved; warnings.

The detailed reports it links to: `playwright_<run_id>_<plan>.json`
(`ScriptRunReport`, see [Playwright execution](#playwright-execution-run-scripts)),
`recovery_<recovery_id>_<plan>.json` (`RecoveryReport`, see
[Failure analysis and self-healing](#failure-analysis-and-self-healing-recover))
and each AI execution record `output/runs/<run_id>/<case>/execution.json`.
Secret values are removed from all of them.
