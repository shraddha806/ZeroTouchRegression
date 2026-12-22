# 1. Overview and 2. Tech Stack

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## 1. Overview

### What it is

The **Zero Touch Regression Engine** is a standalone, terminal-only Python program that takes the test plans
produced by an existing product called **Zero Touch** and turns them into repeatable regression tests:

1. An **AI browser agent** ([Browser Use](https://github.com/browser-use/browser-use) 1.0 driving a real local
   Chromium) executes each test case of the plan **exactly as written**, one step at a time, and verifies every
   expected result.
2. While it does so, the engine records what happened in the page: DOM snapshots, the elements the agent used and
   ranked, verified **Playwright locators** for them.
3. From a test case that passed completely, the engine **generates a plain Playwright (Python) script**, versioned
   and never overwritten.
4. From then on, regressions run **without any AI**: `python main.py run-scripts <plan>` executes the generated
   scripts with pytest + Playwright and writes JSON reports and an Excel sheet.
5. When a script fails, an optional **AI recovery** (self-healing) step analyses the failure, re-executes the test
   case with the AI agent, and only if the application behaves as expected generates a corrected script version.
   Application defects are never "healed".

### Problem it solves

Zero Touch writes test plans (natural-language test cases). Running those by hand, or with an AI agent on every
run, is slow, expensive and non-deterministic. This engine uses the AI **once per test case** to learn how to
perform it, then keeps a deterministic Playwright script that can be re-run cheaply, with clear PASS/FAIL results
(JSON + Excel) and the original expected results kept verbatim.

### Target users

| User | Uses it to |
|---|---|
| QA engineer / tester | Run Zero Touch plans as regressions, read the Excel/JSON results, approve scripts |
| Developer | Debug failures from screenshots, traces, logs and the AI's analysis |
| CI pipeline (not set up yet) | Run `run-scripts` on a schedule; exit code 0/1 gates the build |

### Core features (as implemented)

| Feature | Command | Module |
|---|---|---|
| Read JSON and Zero Touch text/markdown plans; normalize key aliases | `validate`, `inspect` | `regression_engine/test_plan/` |
| Validate plans (missing URL, steps, values, placeholders, vague wording) | `validate` | `test_plan/validator.py` |
| AI execution of each test case, step by step, with structured step reports | `execute`, `run` | `agent/browser_agent.py` |
| DOM capture and locator identification during AI execution | (automatic) | `dom/`, `locators/` |
| Playwright script generation, versioned with a manifest | `generate`, `execute`, `run` | `codegen/` |
| Script approval gate (auto or manual) | `approve` | `codegen/registry.py`, `execution/catalog.py` |
| Deterministic Playwright execution (pytest subprocess per script) | `run-scripts` / `rerun` | `execution/` |
| Failure analysis and AI self-healing (max 2 attempts) | `recover`, `run`, `run-scripts --recover` | `analysis/`, `recovery/` |
| End-to-end controller with 11 stages and live status | `run` (default command) | `pipeline.py` |
| JSON reports, terminal summaries, Excel result sheets | all | `reporting/` |
| Append-only execution history | `history` | `history.py` |
| Secrets via environment variables; redaction everywhere | all | `test_plan/test_data.py`, `redaction.py` |

### Hard constraints (from the project owner; do not violate)

- Separate project. It must **not** import, call, access or modify the existing Zero Touch frontend or backend. The
  only contract is the test plan file (input) and JSON reports (output).
- No frontend: terminal only.
- **Do not generate test plans.** The Zero Touch test plan is the single source of truth; it is never modified
  (the pipeline even hashes it before and after a run).
- The agent executes the actual test plan and **must not invent additional test cases** or weaken expected results.
- Sensitive test data comes from environment variables; passwords, tokens and unnecessary sensitive data are not
  captured (redaction, masked serialization, no input values in DOM snapshots).

### High-level flow

```mermaid
flowchart LR
    P["Zero Touch test plan<br/>(.json / .txt / .md)"] --> R[Reader + Validator]
    R --> A["AI browser agent<br/>(Browser Use + LLM)"]
    A --> D[DOM capture + locators]
    D --> G[Playwright script generator]
    G --> S["generated_scripts/<br/>test_case_v00N.py"]
    S --> X["Playwright execution<br/>(pytest, no AI)"]
    X -->|PASSED| OUT["JSON reports + Excel + history"]
    X -->|FAILED / ERROR| F["Failure analysis +<br/>AI recovery (optional)"]
    F -->|corrected version| S
    F --> OUT
```

## 2. Tech Stack

### Runtime

| Item | Version | Source of truth |
|---|---|---|
| Python | **3.11.9** (README: "Requires Python 3.11+") | `.venv\Scripts\python --version` |
| pip | 24.0 | `.venv\Scripts\python -m pip --version` |
| OS used for development | Windows 10/11 (build 26300), PowerShell | environment |
| Linux/macOS | Supported by the code (process-group kill uses `os.killpg` on POSIX); **not tested** - UNKNOWN / NEEDS CONFIRMATION | `execution/process.py` |
| Engine version | `0.1.0` | `regression_engine/__init__.py` (`__version__`) |
| Script generator version | `1.2` | `codegen/script_generator.py` (`GENERATOR_VERSION`) |
| Locator schema version | `1.0` | `models.py` (`LOCATOR_SCHEMA_VERSION`) |

### Direct dependencies

`requirements.txt` only gives **minimum** versions. There is **no lockfile**. The versions actually installed and
tested (`pip freeze` of `.venv`, 64 tests passing) are:

| Package | `requirements.txt` | Installed (tested) | Used for |
|---|---|---|---|
| `browser-use` | `>=0.7.0` | **1.0.12** | AI browser agent, LLM clients (`ChatBrowserUse`, `ChatOpenAI`, ...), `resolve_model` |
| `playwright` | `>=1.49.0` | **1.65.3** | Browser for the agent (CDP), DOM capture, generated scripts |
| `openpyxl` | `>=3.1` | **3.1.5** | Excel result sheets |
| `python-dotenv` | `>=1.0.1` | **1.2.4** | Loads `.env` into the environment (`main.py`) |
| `pydantic` | `>=2.8.0` | **2.14.3** | All data contracts (`models.py`) |
| `pydantic-settings` | `>=2.4.0` | **2.16.4** | `Settings` from env / `.env` |
| `pytest` | `>=8.0.0` | **9.2.0** | Test suite and the runner of generated scripts |

> **Important:** the code requires **browser-use 1.x** (it uses `ChatBrowserUse`, `browser_use.llm.resolve_model`,
> the code-cell agent and the `bu-4.0` models). `requirements.txt` says `>=0.7.0`, which would allow an
> incompatible 0.x install. Always install `browser-use==1.0.12` (see the pinned command below).

Notable transitive packages (installed by browser-use): `pydantic-ai-slim` 2.66.0 (structured output for failure
analysis, `FunctionModel` in tests), `anthropic` 2.18.0, `openai` 3.66.0, `google-genai` 2.34.0, `cdp-use` 1.4.5,
`browser-harness` 0.1.16, `httpx` 0.29.0, `websockets` 15.0.1.

Pinned install (reproduces the tested environment for the direct dependencies):

```powershell
pip install browser-use==1.0.12 playwright==1.65.3 openpyxl==3.1.5 python-dotenv==1.2.4 pydantic==2.14.3 pydantic-settings==2.16.4 pytest==9.2.0
```

### Browsers

| Browser | Version | Needed for |
|---|---|---|
| Playwright Chromium | build `chromium-1255` (+ `chromium_headless_shell-1255`, `ffmpeg-1013`, `winldd-1007`) installed by `playwright install chromium` under `%LOCALAPPDATA%\ms-playwright` | **Required.** The AI agent only supports Chromium (CDP). |
| Firefox / WebKit | not installed | Optional, only for `run-scripts --browser firefox|webkit` (`playwright install firefox webkit`) |
| Installed Chrome / Edge | any | Optional via `ZTR_BROWSER_CHANNEL=chrome|msedge` |

### External services

| Service | When | Configuration |
|---|---|---|
| LLM provider (default: Browser Use gateway, model `bu-4.0`) | AI execution, failure analysis, recovery. **Not** used by `run-scripts` without `--recover`. | `ZTR_LLM_PROVIDER`, `ZTR_LLM_MODEL`, provider key |
| Script generation model | `generate --model` only. Blank script settings reuse the LLM above. | `ZTR_SCRIPT_LLM_PROVIDER`, `ZTR_SCRIPT_LLM_MODEL`, and that provider's key |
| Alternatives: OpenAI, Anthropic, Google, Azure OpenAI, Ollama (local, OpenAI-compatible `/v1`) | same | see [Configuration](03-configuration.md) |
| The application under test | always | plan `base_url` / `ZTR_BASE_URL` / `--app-url` |

### What is NOT in the stack

| Item | Status |
|---|---|
| Database | None. All state is JSON / JSONL / XLSX files under `output/`. |
| HTTP API / web server | None (the only server is the test-only demo app, `tests/demo_app/server.py`). |
| Frontend | None (terminal only, by requirement). |
| Docker / CI configuration | None in the project - UNKNOWN / NEEDS CONFIRMATION whether one exists elsewhere. Examples are in [Deployment](10-deployment.md). |
| Build tools / packaging (`pyproject.toml`, `setup.py`) | None. Run from source with `python main.py`. |
| Git repository of its own | **None.** `git rev-parse --show-toplevel` returns `C:/Users/shrad`, i.e. the home folder is a git repo and this project is a sub-folder of it. See [Security](12-security.md). |
