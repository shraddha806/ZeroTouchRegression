# 13. Debugging Playbook

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## Where to look first

| Question | File |
|---|---|
| What is the run doing right now? | `output/pipeline/<run>/status.json` (`current_stage` per case), or `python main.py excel` |
| Why did a case get its final status? | `output/reports/regression_<run>.json`, then `plans[].cases[].reason` and `stages[]` |
| What did the AI agent do in each step? | `output/runs/<run>/<case>/execution.json`, then `step_results[].agent_cells` (the code it ran and its output), `actions`, `checks`, `actual_result`, `error` |
| What did the page look like? | `output/runs/<run>/<case>/screenshots/`, `dom/NN_<step>.json` |
| Which element and locator was used? | `output/runs/<run>/<case>/locators.json` (`elements.E<n>.recommended`, `needs_review`) |
| Why was a script not generated? | the `script_generation` stage summary, or `python main.py generate <plan> --case <id>` (prints the reason) |
| Why did a script fail? | `output/script_runs/<run>/<plan>/<case>/failure.json` (structured failure track), `execution.log`, `result.json`, `<step>_failure.png`, `<step>_failure_dom.json`, `trace.zip`; run-level index: `output/script_runs/<run>/failures.jsonl` |
| Why is a chatbot timing/quality clause not asserted in the script? | Expected: AI-judged clauses (timing, coherence, hallucination, instruction adherence) are recorded as `# AI-judged` / `# AI-verified` notes when the AI run already passed; scripts assert only scriptable UI/facts |
| What did recovery conclude? | `output/reports/recovery_<rec>_<plan>.json`, `output/recovery/<rec>/<plan>/<case>/attempt_N/` (`analysis_prompt.md` is exactly what the LLM saw) |
| Unexpected crash in a case | `output/pipeline/<run>/<plan>/<case>/error.log` |
| What the AI agent did, printed while the run is going | the terminal: each step prints expected result, actual result, checks, agent code, agent output, page URL and the failure reason |
| More engine logging | `ZTR_LOG_LEVEL=DEBUG` |
| See the browser | `--headed` (or `ZTR_HEADLESS=false`) |

## Troubleshooting table

| Symptom (message) | Likely cause | Fix |
|---|---|---|
| `BROWSER_USE_API_KEY is required for ZTR_LLM_PROVIDER=browser_use; set it in .env.` | No key | Set it in `.env`, or switch provider |
| An `[ERROR]` from the preflight about the key or model, or a model name like `bu-2-0` rejected | Invalid key, or a 0.x model name | Use `ZTR_LLM_MODEL=bu-4.0` (or `bu-4.0-mini`/`-pro`, `bu-fast`); check the key |
| `Could not launch the browser: Executable doesn't exist ... Run 'playwright install chromium'` | Browser not installed, or a different browsers path (sandboxed shell) | `python -m playwright install chromium`; or set `PLAYWRIGHT_BROWSERS_PATH=%USERPROFILE%\AppData\Local\ms-playwright` |
| `... requires ZTR_BROWSER=chromium (got 'firefox')` | The AI agent only supports Chromium (CDP) | Use firefox/webkit only for `run-scripts --browser` |
| `<path>: Test plan file or directory not found.` | Wrong name or folder | Give the path, or a name inside `ZTR_TEST_PLANS_DIR` (the suffix is optional); run from the project root |
| `Invalid JSON at line X, column Y` | Broken plan JSON | Fix it in Zero Touch (do not hand-edit Zero Touch's source of truth without agreement) |
| `Aborting: fix the errors above before running.` | Validation errors | Read the `[ERROR]` lines (missing URL, values, placeholders, unset env vars) |
| `Test data 'password' has no value; set environment variable(s) APP_PASSWORD` | `${APP_PASSWORD}` is not set | Put it in `.env` or the environment |
| Case FAILED at AI execution; no script generated | The agent judged a step's expected result not met (could be a real defect, or plan wording the AI cannot verify) | Read `execution.json` for the step's `actual_result`/`checks`. For subjective chatbot answers use `--ai-only`. For unverifiable validations ("record the exact timestamp"), raise it with the plan owner |
| `The step exceeded the agent action limit (15 turns).` | A complex step | Raise `ZTR_MAX_AGENT_STEPS`, or split the step in the plan |
| `The agent did not return within Ns and was stopped.` | Slow app or LLM | Raise `ZTR_STEP_TIMEOUT_S` / `ZTR_TEST_CASE_TIMEOUT_S`. After a timeout the agent is unusable for the rest of the case (remaining steps skipped) |
| Generation REJECTED: `the plan action 'fill' was not observed in the browser` | The agent did something else (e.g. set the value via JavaScript) | Re-run; check `agent_cells`; the plan target may be ambiguous |
| Generation REJECTED: `N value(s) were entered but they cannot be matched to the plan's ...` | Typed text differs from the plan value | Check the plan value and test data; re-run |
| Generation REJECTED: `no assertion could be derived from the plan's expected results ...` | Expected results that are not visible on the page, or no expected results | Make the expected results observable (quoted texts, named elements), or use `--ai-only` |
| Generation REJECTED: `element E3 is inside an iframe (not supported yet)` / `prompt dialogs are not supported yet` / `more than one JavaScript dialog in one step` | Known limitation | Use `--ai-only` for that case, or extend `codegen/steps.py` |
| Generation REJECTED: `the generated script would contain a sensitive test data value` | A secret appears in a locator or text | Expected: protection worked. Check why the secret is visible on the page |
| run-scripts BLOCKED: `script vN is awaiting approval: the generator flagged K item(s) for review` | `review_required` (usually unstable locators; AI-judged expected results no longer block review) | Read the `# REVIEW:` comments in the script, then `python main.py approve <plan> --case <id>` |
| BLOCKED: `automatic approval is off, ZTR_SCRIPT_AUTO_APPROVE=false` | Policy | `approve` |
| BLOCKED: `test_x_v001.py was modified after it was generated` | Someone edited the script | Restore it, or regenerate. Scripts must not be edited by hand |
| BLOCKED: `the test case changed in the plan since script vN was generated` | The plan's case fingerprint changed | Re-run the AI execution (`python main.py --plan ... --case ...`) |
| BLOCKED: `sensitive test data is not available; set the environment variable(s): ZTR_TESTDATA_PASSWORD` | Secret missing in this environment | Set it (`.env`/CI secret) |
| BLOCKED: application unreachable (preflight) | URL, VPN or DNS problem | Check the URL / `--app-url`; disable with `ZTR_SCRIPT_PREFLIGHT=false` only if the app blocks HEAD/GET probes |
| BLOCKED: `no generated script: scripts are generated only for test cases that passed AI execution` | Never generated | Run the complete workflow or `execute` first |
| ERROR: `the script did not finish within 600s and was stopped` | Hang | Raise `ZTR_SCRIPT_TIMEOUT_S`; inspect `trace.zip` |
| ERROR: `S3 could not be completed: TimeoutError: Locator.click: Timeout 15000ms exceeded` | Locator no longer matches (UI change) or slow page | `recover`, or raise `ZTR_DEFAULT_TIMEOUT_MS`; inspect the failure DOM |
| FAILED: `assertion failed at S4: <expected result>` | The application did not show the expected result, or the content varies (chatbot answers) | Check the screenshot. If it is a real defect, report it. If the content is dynamic, use `--ai-only` |
| `<name>.xlsx is open in another program; saved as <name>__HHMMSS.xlsx` | Excel locks the file | Close Excel; the data is in the new file |
| `RuntimeError: .../manifest.json is corrupt; move it away to start a new version history` | Hand-edited or truncated manifest | Fix the JSON, or move the folder away |
| `Input should be less than or equal to 2` at startup | `ZTR_MAX_RECOVERY_ATTEMPTS=3` | Maximum is 2 |
| Run interrupted (Ctrl+C) | | `execution.json` marks it interrupted; `status.json` has `finished=false`; `python main.py excel` still renders the partial results |
| Auto-review / permissions blocks deleting `output/manual_check` | Tooling policy in the agent sandbox | Delete it manually; it is a scratch folder |

## Debugging techniques

1. **Reproduce headed:** `python main.py run-scripts <plan> --case <id> --headed` (no AI), or
   `python main.py --plan <plan> --case <id> --headed --no-recover`.
2. **Run the generated script directly:** `python <script>.py --headed --artifacts tmp_artifacts`. It prints each
   step with PASSED/FAILED/ERROR.
3. **Trace viewer:** `python -m playwright show-trace <trace.zip>`. It shows a timeline, DOM snapshots and network
   for the failed run.
4. **Compare with the AI run:** in `playwright_*.json`, every step has `ai_status`, `ai_actual_result` and
   `reproduced`.
5. **Ask the AI:** `python main.py recover <plan>`. It writes `analysis_prompt.md` and the LLM's
   classification, and the agent re-executes the case.
6. **Inspect what the agent was told:** `python main.py inspect <plan> --format prompt`.

## TODO / FIXME / HACK markers

A search of `regression_engine/`, `tests/` and `main.py` for `TODO|FIXME|XXX|HACK` finds **no matches**. (The
validator *detects* `todo`/`fixme`/`tbd` in plan step wording; that is a feature, not a marker.) Generated scripts
may contain `# REVIEW: ...` comments for expected results the generator could not assert.

## Known bugs and limitations

| # | Issue | Impact | Where |
|---|---|---|---|
| 1 | `requirements.txt` allows `browser-use>=0.7.0`, but the code needs **1.x** | A fresh install could pick an incompatible version | `requirements.txt` |
| 2 | No lockfile | Transitive version drift | root |
| 3 | The `run` workflow recovers by default (`ZTR_AUTO_RECOVERY=true`), while `run-scripts` never uses the AI unless `--recover` | Surprising LLM cost in `run` | `config.py`, `main.py` |
| 4 | The AI agent supports only Chromium | `ZTR_BROWSER=firefox` breaks `run`/`execute` | `agent/browser_session.py` |
| 5 | Uses browser-use's private `_daemon_request` to find the current tab | May break on a browser-use upgrade | `agent/browser_agent.py` |
| 6 | Script generation does not support iframes, `prompt()` dialogs, or more than one dialog per step | REJECTED generation | `codegen/steps.py` |
| 7 | Chatbot answers vary between runs; recorded fact assertions (names, dates, numbers) can fail on a correct but differently worded answer | False FAILs | `codegen/assertions.py`; use `--ai-only` |
| 8 | DeepAI timing wording ("record exact timestamp", "begins within 5 seconds") used to make the agent fail successful chats on evidence gaps | Agent prompts now treat generation indicators and approximate timestamps as meeting those checks when the answer content is otherwise correct | `agent/prompts.py`; re-run `python main.py --plan DeepAI --ai-only` |
| 9 | Agent-reported action names are matched by substring against page actions (`navigate`, `wait`, `open`, `scroll`, ...) | An element action whose name contains such a word could be misread as a page action | `locators/manager.py` (`_reported_action`) |
| 10 | The preflight treats any HTTP error response (4xx/5xx) as "reachable" | A 500-ing app is not BLOCKED; it fails later as ERROR/FAILED | `execution/runner.py::_unreachable` |
| 11 | No retention: `output/` grows without bound (screenshots, traces, agent workspaces) | Disk usage | everything |
| 12 | `output_demo_check/` is not git-ignored | Could be committed | `.gitignore` |
| 13 | `EXIT_NOT_IMPLEMENTED` (2) is unreachable today; argparse also uses 2 | Ambiguous exit code 2 | `main.py` |
| 14 | `test_locators.py`, `test_script_runner.py`, `test_recovery.py` and `test_pipeline.py` launch Chromium but are not marked `browser` | `-m "not browser"` is not a fast filter | `tests/` |
| 15 | A case whose steps all passed but has skipped steps resolves to `ERROR` | Edge case in reporting | `agent/recorder.py::_case_status` |
| 16 | The text-plan parser depends on the exact Zero Touch markdown headings | A format change in Zero Touch breaks reading | `test_plan/text_plan.py` |
| 17 | The project folder is not its own git repository (it is inside `C:/Users/shrad`) | Risk of committing unrelated or secret files; no history | environment |
