# 10. Rebuild From Scratch Guide

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

Goal: a fresh machine ends up with a working engine that passes its 64 tests and runs a plan. Commands are for
**Windows PowerShell** (the development platform); Linux/macOS equivalents are given where they differ. Each step
has a **Verify** check. Do not continue until it passes.

There are two ways to get the source:

- **A.** Copy the project folder (or clone it, once it has its own repository; see [Security](12-security.md)).
- **B.** Recreate every file from this documentation: [docs/source/](source/README.md) contains the verbatim
  source of every file, and step 4 extracts it automatically.

## Step 0: Prerequisites

| Need | Version | Verify |
|---|---|---|
| Python | 3.11.x (tested: 3.11.9) | `python --version` prints `Python 3.11.9` (any 3.11.x should work; 3.12+ is UNKNOWN / NEEDS CONFIRMATION) |
| Internet access | | pip, the Playwright browser download, the LLM provider |
| An LLM provider key | default: a Browser Use key | Needed for AI execution, not for `run-scripts` |
| Disk | about 1.5 GB (venv + Chromium) | |

## Step 1: Create the project folder and virtual environment

```powershell
mkdir C:\work\Zero_Touch_Regression; cd C:\work\Zero_Touch_Regression
python -m venv .venv
.venv\Scripts\Activate.ps1          # Linux/macOS: source .venv/bin/activate
python -m pip install --upgrade pip==24.0
```

**Verify:** `python -c "import sys; print(sys.prefix)"` prints a path ending in `.venv`.

## Step 2: Install the pinned dependencies

```powershell
pip install browser-use==1.0.12 playwright==1.65.3 openpyxl==3.1.5 python-dotenv==1.2.4 pydantic==2.14.3 pydantic-settings==2.16.4 pytest==9.2.0
```

Do **not** install `requirements.txt` alone: its `browser-use>=0.7.0` allows an incompatible 0.x version.

**Verify:**

```powershell
python -c "import browser_use, playwright, openpyxl, dotenv, pydantic, pydantic_settings, pytest; from importlib.metadata import version as v; print(v('browser-use'), v('playwright'), v('pydantic'))"
```

It should print `1.0.12 1.65.3 2.14.3`.

## Step 3: Install the Playwright browser

```powershell
python -m playwright install chromium
# Linux: python -m playwright install --with-deps chromium
```

**Verify:**

```powershell
python -c "from playwright.sync_api import sync_playwright as s; p=s().start(); b=p.chromium.launch(); print('chromium', b.version); b.close(); p.stop()"
```

If it fails with "Executable doesn't exist" inside a sandboxed shell, set
`$env:PLAYWRIGHT_BROWSERS_PATH="$env:USERPROFILE\AppData\Local\ms-playwright"`.

## Step 4: Create the source files

**Option A:** copy the folder, then skip to Step 5.

**Option B:** copy `docs/source/*.md` to the new machine, save the following as `extract_source.py` and run it:

```python
"""Recreate the project files from docs/source/*.md (the blueprint's source appendix)."""
import re
import sys
from pathlib import Path

source_dir, target = Path(sys.argv[1]), Path(sys.argv[2])
block = re.compile(r"^## `([^`]+)`\n\n\d+ lines\.\n\n````[a-z]*\n(.*?)\n?````$", re.S | re.M)
count = 0
for md in sorted(source_dir.glob("[0-9]*.md")):
    for rel, body in block.findall(md.read_text(encoding="utf-8")):
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body + "\n" if body else "", encoding="utf-8")
        count += 1
print(f"extracted {count} files into {target}")
```

```powershell
python extract_source.py <path-to>\docs\source C:\work\Zero_Touch_Regression
mkdir test_plans, output -Force
```

This recreates every file listed in [Folder Structure](02-architecture.md#4-folder-structure), except the large
`test_plans/DeepAI.txt`. That file is identical to `tests/fixtures/deepai_text_plan.txt`, so copy it:
`Copy-Item tests\fixtures\deepai_text_plan.txt test_plans\DeepAI.txt`.

If you are writing the code by hand instead, create the packages in this dependency order:

| Order | Files | Depends on |
|---|---|---|
| 1 | `regression_engine/__init__.py`, `config.py`, `utils.py`, `redaction.py`, `models.py`, `history.py` | pydantic, pydantic-settings |
| 2 | `test_plan/` (`test_data.py`, `normalizer.py`, `text_plan.py`, `reader.py`, `validator.py`, `selection.py`, `fingerprint.py`, `agent_task.py`, `__init__.py`) | 1 |
| 3 | `dom/` (`recorder.js`, `sanitize.py`, `interactions.py`, `capture.py`), `locators/` (`identifier.py`, `store.py`, `manager.py`) | 1, playwright |
| 4 | `agent/` (`llm_provider.py`, `browser_session.py`, `prompts.py`, `recorder.py`, `browser_agent.py`) | 1-3, browser-use |
| 5 | `codegen/` (`common.py`, `values.py`, `evidence.py`, `assertions.py`, `steps.py`, `render.py`, `registry.py`, `script_generator.py`) | 1-3 |
| 6 | `execution/` (`process.py`, `results.py`, `catalog.py`, `runner.py`) | 1, 2, 5 |
| 7 | `reporting/` (`reporter.py`, `excel.py`), `analysis/failure_analyzer.py`, `recovery/ai_recovery.py` | 1-6, openpyxl, pydantic-ai |
| 8 | `pipeline.py`, `main.py` | everything |
| 9 | `tests/` (+ `demo_app/`, `fixtures/`), `pytest.ini`, `requirements.txt`, `.gitignore`, `.env.example` | |

**Verify (files):**

```powershell
python -c "import regression_engine, regression_engine.pipeline, regression_engine.recovery; print(regression_engine.__version__)"
python main.py --version
```

These should print `0.1.0` and then `ztr 0.1.0`.

## Step 5: Configure

```powershell
Copy-Item .env.example .env
notepad .env      # set BROWSER_USE_API_KEY=<your key>  (or choose another ZTR_LLM_PROVIDER and its key)
```

**Verify:** `python main.py config` prints the settings, with the key shown as `****` (never the value) and
`llm_model = bu-4.0`.

## Step 6: Validate the plans (no browser, no LLM)

```powershell
python main.py validate test_plans/sample_login_plan.json
python main.py inspect DeepAI
```

**Verify:**

- `sample_login_plan.json` shows `VALID` with 1 warning, because the password is stored in plain text. Exit code 0.
- `inspect DeepAI` lists 5 test cases, `S1-TC1` ... `S1-TC5`, with `Application: https://deepai.org/chat`.

## Step 7: Run the test suite (no LLM, no API key needed)

```powershell
python -m pytest -q
```

**Verify:** `64 passed` (about 9 minutes; the browser tests launch real Chromium against the local demo app, with
the LLM replaced by `tests/scripted_model.py`). Faster subset without the end-to-end tests:

```powershell
python -m pytest -q tests/test_test_plan_reader.py tests/test_text_plan.py tests/test_assertion_planner.py
```

This should print `23 passed`.

## Step 8: End-to-end self-test with the real LLM

```powershell
# terminal 1
python -m tests.demo_app.server                       # http://127.0.0.1:8765/login.html
# terminal 2
$env:DEMO_PASSWORD = "<the demo password from tests/demo_app/site/login.html>"
python main.py --plan tests/demo_app/demo_plan.json --headed
python main.py run-scripts tests/demo_app/demo_plan.json
```

**Verify:**

- The first command's final summary shows `[PASSED      ] TC-DEMO-001 ...` and `Summary: 1 test case(s) in 1
  plan(s): 1 PASSED`, and it writes `output/reports/regression_<run>.json/.xlsx`.
- The script exists at `output/generated_scripts/DEMO-SELFTEST/TC-DEMO-001/test_tc_demo_001_v001.py`.
- `run-scripts` prints `PASSED` without any LLM call and writes `output/reports/playwright_<run>.xlsx`.

## Step 9: A real Zero Touch plan

```powershell
python main.py --plan DeepAI --case S1-TC1 --headed     # AI once: generates the script
python main.py run-scripts DeepAI --case S1-TC1         # every regression afterwards: plain Playwright
```

**Verify:** `output/generated_scripts/AI-Chatbot-Eval-001/S1-TC1/` contains `manifest.json` and
`test_s1_tc1_v001.py`. `run-scripts` reports PASSED or FAILED with an Excel sheet. In the original environment,
the v4 script passed in 14.6 s. Note that the DeepAI plan's other cases include a "record the exact completion
timestamp" validation that the AI may judge as not met; see [Debugging](11-debugging.md#known-bugs-and-limitations).
