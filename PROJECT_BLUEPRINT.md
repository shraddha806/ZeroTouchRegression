# Zero Touch Regression Engine - Project Blueprint

This is the master document for the project. It is written so that a developer or an LLM **with no access to the
code** can understand, rebuild, run, debug and deploy the engine. Because the full material is large, it is split
into chapters under [`docs/`](docs/) plus a verbatim source appendix under [`docs/source/`](docs/source/README.md).
This file is the index, a summary of every chapter, and the final SELF-CHECK.

Anything that could not be verified from the project itself is marked **UNKNOWN / NEEDS CONFIRMATION**.

For a one-page orientation, read [`AI_CONTEXT.md`](AI_CONTEXT.md) first.

---

## Index

| # | Section | Chapter |
|---|---|---|
| 1 | Project Overview | [docs/01-overview.md](docs/01-overview.md) |
| 2 | Tech Stack (exact versions) | [docs/01-overview.md#2-tech-stack](docs/01-overview.md#2-tech-stack) |
| 3 | Architecture (Mermaid diagrams) | [docs/02-architecture.md](docs/02-architecture.md) |
| 4 | Folder Structure (annotated) | [docs/02-architecture.md#4-folder-structure](docs/02-architecture.md#4-folder-structure) |
| 5 | Environment and Configuration (every variable, `.env.example`) | [docs/03-configuration.md](docs/03-configuration.md) and [`.env.example`](.env.example) |
| 6 | Data Layer (output files, schemas, enums, ER diagram) | [docs/04-data-layer.md](docs/04-data-layer.md) |
| 7 | Backend / API (the CLI: commands, exit codes, Python API) | [docs/05-cli-reference.md](docs/05-cli-reference.md) |
| 8 | Frontend (not applicable: terminal only) | [docs/06-frontend.md](docs/06-frontend.md) |
| 9 | Core Business Logic (verbatim critical code) | [docs/07-core-logic.md](docs/07-core-logic.md) |
| 10 | Rebuild From Scratch (step by step, with verification) | [docs/08-rebuild-guide.md](docs/08-rebuild-guide.md) |
| 11 | Run, Build and Test | [docs/09-run-build-test.md](docs/09-run-build-test.md) |
| 12 | Deployment Guide and checklist | [docs/10-deployment.md](docs/10-deployment.md) |
| 13 | Debugging Playbook (troubleshooting, TODO/FIXME, known bugs) | [docs/11-debugging.md](docs/11-debugging.md) |
| 14 | Security Review | [docs/12-security.md](docs/12-security.md) |
| 15 | Improvement Roadmap | [docs/13-roadmap.md](docs/13-roadmap.md) |
| 16 | Glossary and Conventions | [docs/14-glossary.md](docs/14-glossary.md) |
| A | Verbatim source of every project file (76 files) | [docs/source/README.md](docs/source/README.md) |
| - | SELF-CHECK | [below](#self-check) |

---

## Summary of each section

### 1. Overview

A standalone, terminal-only Python program. It takes test plans written by the existing **Zero Touch** product
(JSON, or Zero Touch markdown/text), has an **AI browser agent** (Browser Use 1.0 + an LLM, driving local
Chromium) execute each test case exactly as written, records DOM snapshots and verified Playwright locators, and
generates a **plain Playwright (Python) script** for every case that passed. Later regressions run those scripts
with pytest and **no AI**. When a script fails, optional **AI recovery** classifies the failure and, only for
automation issues (locator change, timing, browser state), generates a corrected script version. Application
defects are reported, never "healed".

Hard constraints from the owner: separate project (never touches the Zero Touch frontend or backend); no frontend;
never generate or modify test plans; never invent test cases; secrets only from environment variables; no
passwords or tokens in any output.

### 2. Tech stack

Python 3.11.9 (pip 24.0) on Windows. Tested direct dependencies: `browser-use==1.0.12`, `playwright==1.65.3`
(Chromium build 1255), `openpyxl==3.1.5`, `python-dotenv==1.2.4`, `pydantic==2.14.3`,
`pydantic-settings==2.16.4`, `pytest==9.2.0`. There is no database, web server, frontend, Docker, CI or packaging.
`requirements.txt` gives minimum versions only and wrongly allows `browser-use>=0.7.0`; the code needs 1.x.

### 3. Architecture

A modular monolith with layers: CLI (`main.py`), then the controller (`regression_engine/pipeline.py`), then
domain packages (`test_plan`, `agent`, `dom`, `locators`, `codegen`, `execution`, `analysis`, `recovery`,
`reporting`), with shared `models.py`, `config.py`, `redaction.py`, `history.py` and `utils.py`. All state is
files under `output/`. The complete workflow has **11 stages** per test case:

```mermaid
flowchart LR
    A[plan_reading] --> B[plan_validation] --> C[ai_execution] --> D[dom_capture] --> E[locator_identification]
    E --> F[script_generation] --> G[script_validation] --> H[playwright_execution]
    H -->|failed| I[failure_classification] --> J[ai_recovery] --> K[final_result]
    H -->|passed| K
```

### 4. Folder structure

```text
Zero_Touch_Regression/
├── main.py                 CLI entry point (argparse; all commands)
├── requirements.txt        minimum versions (see the pinned install in docs/01)
├── pytest.ini              test configuration for the project's own tests
├── .env.example            every environment variable, placeholders only
├── .env                    local secrets (git-ignored; never documented or printed)
├── README.md               original user readme
├── PROJECT_BLUEPRINT.md    this file
├── AI_CONTEXT.md           one-page summary
├── regression_engine/      the engine (see docs/02 for every module)
├── tests/                  64 pytest tests, a demo app (tests/demo_app) and fixtures
├── test_plans/             input plans: DeepAI.txt, sample_login_plan.json
├── docs/                   this blueprint's chapters + docs/source (verbatim code) + build_source_appendix.py
├── output/                 generated: runs, scripts, reports, history (ignored by these docs; described in docs/04)
├── output_demo_check/      generated by an earlier demo run (not git-ignored)
└── .venv/                  virtual environment (ignored)
```

### 5. Environment and configuration

`main.py` loads `.env` with python-dotenv; `regression_engine/config.py` (`Settings`, pydantic-settings, prefix
`ZTR_`) reads it. The key variables are `ZTR_LLM_PROVIDER` (default `browser_use`), `ZTR_LLM_MODEL` (`bu-4.0`),
the matching provider key (`BROWSER_USE_API_KEY`, `OPENAI_API_KEY`, ...), `ZTR_BASE_URL`, `ZTR_BROWSER`,
`ZTR_HEADLESS`, `ZTR_AUTO_RECOVERY`, `ZTR_SCRIPT_AUTO_APPROVE`, `ZTR_OUTPUT_DIR`, and test-data overrides
`ZTR_TESTDATA_<NAME>`. The full list with defaults is in [docs/03](docs/03-configuration.md);
[`.env.example`](.env.example) contains placeholders only.

### 6. Data layer

No database. Pydantic models in `models.py` are the schema; every output file is a JSON dump of one of them,
written atomically. The main outputs are `output/runs/` (AI executions), `output/generated_scripts/` (versioned
scripts plus `manifest.json` and `index.json`), `output/script_runs/`, `output/recovery/`, `output/reports/`
(JSON + Excel), `output/pipeline/<run>/status.json` (live) and `output/history/executions.jsonl`.

Final verdicts (`CaseStatus`): `PASSED`, `RECOVERED`, `FAILED`, `NEEDS_REVIEW`, `BLOCKED`, `ERROR`.

### 7. Backend / API (CLI)

| Command | LLM | Purpose |
|---|---|---|
| `python main.py --plan <plan>` (`run`, default) | yes | Complete 11-stage workflow |
| `validate <plan>` / `inspect <plan>` | no | Check and show the parsed plan |
| `execute <plan>` | yes | AI execution and script generation only |
| `generate <plan>` | no | Scripts from earlier AI runs |
| `run-scripts <plan>` (`rerun`) | only with `--recover` | Deterministic Playwright regression |
| `recover <plan>` | yes | AI recovery for a failed Playwright report |
| `approve <plan> --case/--tag/--all` | no | Approve scripts (gate before execution) |
| `excel`, `history`, `config`, `--version` | no | Reporting and diagnostics |

Exit code 0 means success, 1 means failures or errors, and 2 is an argparse error (or the unused legacy
`EXIT_NOT_IMPLEMENTED`).

### 8. Frontend

None, by requirement. The only HTML is the test-only demo site in `tests/demo_app/site/`.

### 9. Core business logic

These are covered with verbatim code in [docs/07](docs/07-core-logic.md):

- the status model;
- plan normalization (key aliases, text-plan parsing, environment-variable test data);
- AI execution (one browser-use Agent per case, later steps added with `add_new_task`, structured step reports);
- locator ranking (`role` > `label` > `placeholder` > `test_id` > `css` > `xpath`, each verified with
  Playwright);
- script generation and gating (hash, plan fingerprint, approval, no secrets in scripts);
- pytest subprocess execution;
- the failure-classification and recovery decision table;
- redaction.

### 10. Rebuild

[docs/08](docs/08-rebuild-guide.md) gives nine steps, each with a verification command:

1. Install Python 3.11 and create a virtual environment.
2. Install the pinned dependencies.
3. Run `playwright install chromium`.
4. Recreate the source files from [docs/source](docs/source/README.md) with the included `extract_source.py`.
5. Copy `.env.example` to `.env`.
6. Run `validate`.
7. Run the pytest suite (no LLM needed).
8. Run the demo app end to end with a real LLM.
9. Run a real Zero Touch plan.

### 11. Run, build and test

There is no build step. Use `python main.py ...` to run. The tests run with `python -m pytest -q`: 64 tests,
all mocked or scripted, so they need no LLM or API key. They do need Chromium, and the full suite takes a few
minutes. The fast pure-Python subset is `tests/test_test_plan_reader.py`, `tests/test_text_plan.py` and
`tests/test_assertion_planner.py`.

### 12. Deployment

There is no deployment today; it runs on a developer's Windows machine. The chapter gives options:

- Windows Task Scheduler;
- Docker (an example only);
- CI (a GitHub Actions example).

It also covers the recommended operating model, a pre-deployment checklist and rollback. All of this is
UNKNOWN / NEEDS CONFIRMATION, because no target environment is defined.

### 13. Debugging

The chapter covers where to look first: the live `pipeline/<run>/status.json`, `execution.log`, failure
screenshots, `trace.zip`, and `error.log`. It also has a troubleshooting table of symptoms, causes and fixes.
There are no TODO or FIXME markers in the code. It lists 17 known bugs and limitations. The important ones:

- `requirements.txt` allows browser-use 0.x.
- `run` recovers by default.
- The AI agent supports Chromium only.
- Chatbot answers vary between runs, so recorded fact assertions can fail.
- DeepAI TC2 to TC5 have no scripts yet. The plan asks to "record the exact completion timestamp", and the
  decision on how to handle this is pending with the owner.

### 14. Security

Strengths:

- Secrets come from the environment only.
- Values are masked when serialized.
- Logs, reports and DOM snapshots are redacted, and snapshots never store input values.
- Scripts are hash-checked and approval-gated.
- Telemetry is off.

The main risks:

- The project is not its own git repository: it sits inside a git repo rooted at the user's home folder.
- An API key is stored in plaintext in `.env`, so rotate it.
- Screenshots and traces may show sensitive page content.
- No dependency scan has been run (UNKNOWN).

### 15. Roadmap

- Quick wins: pin `browser-use>=1.0,<2`, add a lockfile, mark the browser tests, ignore `output_demo_check/`,
  and add retention.
- Medium term: CI, coverage, a decision on the DeepAI timestamp question, and tolerant chatbot assertions.
- Long term: packaging, parallel runs, and iframe and dialog support in codegen.

### 16. Glossary

Plan, test case, step, expected result, run ID, locator, element ref, manifest, approval, fingerprint, recovery,
automation issue versus application defect, and so on. The naming conventions are in
[docs/14](docs/14-glossary.md). The git workflow is UNKNOWN / NEEDS CONFIRMATION.

---

## Files covered and files deliberately excluded

**Covered** (76 files, all reproduced verbatim in [docs/source](docs/source/README.md)):

- 5 root files: `main.py`, `requirements.txt`, `pytest.ini`, `.gitignore`, `.env.example`
- 52 files of `regression_engine/` (all modules, `__init__.py` files and `dom/recorder.js`)
- 18 files of `tests/` (the test files, `scripted_model.py`, the demo app and its HTML, and the fixtures)
- `test_plans/sample_login_plan.json`

**Excluded but described:**

| Path | Why excluded | Where described |
|---|---|---|
| `test_plans/DeepAI.txt` | Byte-identical to `tests/fixtures/deepai_text_plan.txt`, which is in the appendix. To restore it, copy the fixture. | [docs/08](docs/08-rebuild-guide.md) step 4 |
| `README.md` | The original user readme (53 KB of prose). Not needed to rebuild; this blueprint supersedes it. | - |
| `.env` | Contains real secrets. Only variable **names** are documented. | [docs/03](docs/03-configuration.md) |
| `.venv/` | Third-party installed packages | [docs/01](docs/01-overview.md), [docs/08](docs/08-rebuild-guide.md) |
| `output/`, `output_demo_check/` | Generated at runtime (JSON, PNG, ZIP, XLSX, generated scripts) | [docs/04](docs/04-data-layer.md) |
| `__pycache__/`, `*.pyc` | Bytecode | - |
| `%LOCALAPPDATA%\ms-playwright` | Browser binaries, outside the project | [docs/01](docs/01-overview.md) |

The appendix is regenerated with `python docs/build_source_appendix.py`. The script never reads `.env`.

---

## SELF-CHECK

The check simulated a rebuild by someone who has only these documents. It ran on 2026-12-15 on the development
machine.

### What was done

| # | Check | Result |
|---|---|---|
| 1 | Extract every file from `docs/source/*.md` with the `extract_source.py` script from [docs/08](docs/08-rebuild-guide.md) into an empty folder (`output/rebuild_check_20261215-124948/project`) | 76 files extracted |
| 2 | Compare every extracted file with the original (line endings normalized) | **76 compared, 0 differ**. `test_plans/DeepAI.txt` is restored by copying its identical fixture, as rebuild step 4 says. |
| 3 | `python main.py --version` in the rebuilt copy | `ztr 0.1.0` |
| 4 | `python main.py validate test_plans/sample_login_plan.json` in the rebuilt copy | `VALID (0 error(s), 1 warning(s))`, exit 0. The warning is expected: the sample plan stores a demo password in plain text. |
| 5 | `pytest` in the rebuilt copy: the plan reader, text plan, assertion planner, locator and script generator tests (the last two launch Chromium) | **39 passed** in 37 s |
| 6 | The same three pure test files in the original project | 23 passed |
| 7 | Every relative link in `docs/*.md` resolves | All resolve, now that this file exists |
| 8 | Secret scan of `docs/`, `docs/source/` and `.env.example`: key patterns (`bu_`, `sk-`, `AIza`, `ghp_`) plus an exact match against the real key in `.env` | **No secrets found** |
| 9 | Commands and examples in the docs were run against the code (`validate`, `inspect DeepAI`, `--version`, slug rules, pytest flags, Excel columns) | Corrected where wrong. The fixes cover the temperature handling, Agent reuse, parameter names, pytest flags, the `ZTR_APP_URL` condition, Excel columns, browser markers and the `ZTR_AUTO_RECOVERY` comment. |

### Gaps found and how they were handled

| Gap | Status |
|---|---|
| `requirements.txt` allows an incompatible `browser-use` 0.x | Documented, with the exact pinned install command in [docs/01](docs/01-overview.md) and [docs/08](docs/08-rebuild-guide.md). The code was not changed. |
| No lockfile; transitive versions could drift | The tested transitive versions are listed in [docs/01](docs/01-overview.md). |
| `.env.example` had a misleading `ZTR_AUTO_RECOVERY` comment and a duplicated `ANONYMIZED_TELEMETRY` | **Fixed.** |
| The end-to-end LLM steps (rebuild steps 8 and 9) were not re-run during the self-check, because they need an API key and cost money | They were verified earlier in the project: DeepAI TC1 script v4 passed in 14.6 s. Re-running them is left to the reader. |
| Full 64-test suite not re-run inside the rebuilt copy (39 of 64 run there) | The full suite passed in the original environment earlier. A byte-identical source makes the result transferable. |
| Linux/macOS support | UNKNOWN / NEEDS CONFIRMATION (implemented, never tested) |
| Python 3.12+ compatibility | UNKNOWN / NEEDS CONFIRMATION |
| Deployment target, CI, Docker image tag | UNKNOWN / NEEDS CONFIRMATION |
| Test coverage percentage | UNKNOWN / NEEDS CONFIRMATION (no `pytest-cov`) |
| Dependency vulnerability status | UNKNOWN / NEEDS CONFIRMATION (run `pip-audit`) |
| Git workflow and branch conventions | UNKNOWN / NEEDS CONFIRMATION (the project is not its own repository) |
| How DeepAI TC2 to TC5 should treat "record the exact completion timestamp" | UNKNOWN / NEEDS CONFIRMATION (an owner decision) |

### Clean-up

The self-check left two items that are safe to delete: the folder `output/rebuild_check_20261215-124948/` and the
script `output/extract_source_*.py`.
