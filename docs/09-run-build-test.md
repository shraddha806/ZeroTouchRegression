# 11. Run, Build and Test

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

Run everything from the project root, with the virtual environment active (`.venv\Scripts\Activate.ps1`), or call
`.venv\Scripts\python` directly.

## Run (development)

| Goal | Command |
|---|---|
| Complete workflow, browser visible | `python main.py --plan DeepAI --headed` |
| One test case | `python main.py --plan DeepAI --case S1-TC1` |
| Without recovery | `python main.py --plan DeepAI --no-recover` |
| AI judgement only (chatbot answers; no scripts) | `python main.py --plan DeepAI --ai-only` |
| Against another environment | `python main.py --plan X --app-url https://staging.example.com` |
| AI execution only (+ generation) | `python main.py execute DeepAI --headed` |
| Regenerate scripts from earlier AI runs | `python main.py generate DeepAI [--run RUN_ID]` |
| Regression with no AI | `python main.py run-scripts DeepAI [--browser firefox] [--headed]` |
| Run a generated script on its own | `python output/generated_scripts/AI-Chatbot-Eval-001/S1-TC1/test_s1_tc1_v004.py --headed` |
| Open a failure trace | `python -m playwright show-trace output/script_runs/<run>/<plan>/<case>/trace.zip` |
| Excel sheet of the latest run (also mid-run) | `python main.py excel` |
| Demo app for experiments | `python -m tests.demo_app.server --port 8765` |

There is **no hot reload or watch mode**. Each command is a fresh process.

## Build

There is no build step, packaging or bundling. The program runs from source. Artifacts that a "release" would
consist of:

| Artifact | How |
|---|---|
| Source | the folder (minus `.venv/`, `output/`, `.env`) |
| Dependency lock | `pip freeze > requirements.lock.txt` (not present today; recommended) |
| Generated scripts | `output/generated_scripts/` (valuable: holds the versions and approvals) |

## Test

| Command | What | Time |
|---|---|---|
| `python -m pytest -q` | All 64 tests | about 9 min |
| `python -m pytest -q -m "not browser"` | Skips the two modules marked `browser` (`test_browser_agent.py`, `test_script_generator.py`). Note: `test_locators.py`, `test_script_runner.py`, `test_recovery.py` and `test_pipeline.py` also launch Chromium but are **not** marked. | several minutes |
| `python -m pytest -q tests/test_test_plan_reader.py tests/test_text_plan.py tests/test_assertion_planner.py` | 23 pure-Python tests | about 3 s |
| `python -m pytest -q tests/test_pipeline.py -k complete_workflow` | One end-to-end controller test | a few minutes |

**No API key is needed.** `tests/scripted_model.py` is a Pydantic AI `FunctionModel` that replaces the LLM. It
writes the real Browser Use code cells that a model would write (`DEMO_SCRIPTS` per step `S2` ... `S12`). It
answers failure-analysis requests by keyword ("Invalid username or password" gives `application_defect`; "timed
out waiting for an element" gives `locator_change`). Everything else runs for real: the browser-use agent loop,
Chromium, DOM capture, locators, generation, pytest + Playwright and recovery.

### Test inventory

| File | Tests | Covers |
|---|---|---|
| `tests/test_test_plan_reader.py` | 11 | key aliasing, test data (`${VAR}`, `ZTR_TESTDATA_*`), selection, validation errors and warnings, name resolution |
| `tests/test_text_plan.py` | 4 | parsing the DeepAI text export (`tests/fixtures/deepai_text_plan.txt`) |
| `tests/test_assertion_planner.py` | 8 | assertion derivation (quoted text, facts, dates, titles, typed-text exclusion) |
| `tests/test_locators.py` | 10 | locator candidates, ranking, verification and secrets on the demo app |
| `tests/test_browser_agent.py` | 6 | the AI agent loop against the demo app: pass, failure, action limit, time limit, unreachable app |
| `tests/test_script_generator.py` | 6 | generation, versioning (`unchanged`), rejection rules, running the script (pass, and fail with a wrong password) |
| `tests/test_script_runner.py` | 7 | PASSED with reproduction, FAILED with screenshot and trace, ERROR (missing element, time limit), every BLOCKED reason |
| `tests/test_recovery.py` | 5 | renamed button (RECOVERED, v2), always-failing login (FAILED, defect), wrong password (NEEDS_REVIEW), erroring agent (2 attempts, NEEDS_REVIEW) |
| `tests/test_pipeline.py` | 7 | complete workflow with history and preservation, failing script through recovery, an agent crash in one case, AI failure, unreadable and invalid plans |
| **Total** | **64** | |

The demo app (`tests/demo_app/site/`) has three pages:

- `login.html`: a sign-in form with an error alert;
- `profile.html`: a country dropdown, a newsletter checkbox, plan radio buttons, a save modal, a delete
  `confirm()` dialog and a help link;
- `help.html`.

It is served by `tests/demo_app/server.py` (`ThreadingHTTPServer` on 127.0.0.1; `start_server(port=0)` in
tests picks a free port).

Coverage measurement is not set up (no `pytest-cov`). Coverage is UNKNOWN / NEEDS CONFIRMATION.

## Lint and format

No linter or formatter configuration exists (no ruff, flake8, black, mypy or pre-commit). The code style is
consistent with roughly 120-character lines, type hints throughout, and `from __future__`-free Python 3.11
syntax (`X | None`). The only lint marker is `# noqa: E402` in `agent/browser_agent.py`, because
`ANONYMIZED_TELEMETRY` must be set before importing browser-use. Recommended: `ruff check .` with
`line-length = 120`.
