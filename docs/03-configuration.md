# 5. Environment and Configuration

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## How configuration is loaded

1. `main.py` calls `dotenv.load_dotenv()` first: every line of `.env` in the **current working directory** is put
   into `os.environ` (existing environment variables win). This is how plan-referenced variables such as
   `APP_PASSWORD` and `ZTR_TESTDATA_*` overrides reach the engine.
2. `regression_engine/config.py` defines `Settings(BaseSettings)` with
   `SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")`. Each field has an `alias`
   equal to the environment variable name.
3. A validator turns blank strings into `None` for the optional fields (`ZTR_LLM_TEMPERATURE`,
   `ZTR_LLM_REASONING`, `ZTR_LLM_BASE_URL`, `ZTR_BROWSER_CHANNEL`, `ZTR_BASE_URL` and every API key/endpoint), so
   `KEY=` in `.env` means "not set".
4. `get_settings()` is `@lru_cache`d: one `Settings` instance per process. CLI flags (`--headed`, `--browser`)
   mutate that instance.
5. `python main.py config` prints the effective settings; values of fields whose name contains `key` or `secret`
   are printed as `****`.

**Run the CLI from the project root**: `.env`, `test_plans/` and `output/` are resolved relative to the current
directory.

## Every environment variable

### Read by `Settings` (`regression_engine/config.py`)

| Variable | Type | Default | Required | Purpose |
|---|---|---|---|---|
| `ZTR_LLM_PROVIDER` | enum | `browser_use` | no | `browser_use` \| `openai` \| `anthropic` \| `google` \| `azure_openai` \| `ollama` |
| `ZTR_LLM_MODEL` | str | `bu-4.0` | yes (non-empty) | Model name. browser_use: `bu-4.0`, `bu-4.0-mini`, `bu-4.0-pro`, `bu-fast` (`bu-2-0` is a 0.x model and is rejected). azure_openai: the deployment name. |
| `ZTR_LLM_TEMPERATURE` | float | unset | no | Passed to the OpenAI and Ollama clients only (`llm_provider.py`). Leave blank for reasoning models. |
| `ZTR_LLM_REASONING` | str | unset | no | `low` \| `medium` \| `high`; passed as `reasoning=` to the browser-use Agent (`browser_agent.py` line ~429). |
| `ZTR_LLM_BASE_URL` | str | unset | no | OpenAI-compatible server for `ZTR_LLM_PROVIDER=openai`; when set, `OPENAI_API_KEY` becomes optional. |
| `ZTR_SCRIPT_LLM_PROVIDER` | enum | unset | no | Model provider for `generate --model` only. Blank uses `ZTR_LLM_PROVIDER`. Set together with `ZTR_SCRIPT_LLM_MODEL`. |
| `ZTR_SCRIPT_LLM_MODEL` | str | unset | no | Model name for `generate --model` only. Blank uses `ZTR_LLM_MODEL`. GPT-6.2 Sol is `gpt-6.2-sol` with provider `openai`. |
| `BROWSER_USE_API_KEY` | secret | unset | **yes for `browser_use`** | Browser Use gateway key. Checked with a free preflight request before any browser starts. |
| `OPENAI_API_KEY` | secret | unset | yes for `openai` (unless base URL), and for script generation when `ZTR_SCRIPT_LLM_PROVIDER=openai` | |
| `ANTHROPIC_API_KEY` | secret | unset | yes for `anthropic` | |
| `GOOGLE_API_KEY` | secret | unset | yes for `google` | |
| `AZURE_OPENAI_API_KEY` | secret | unset | yes for `azure_openai` | Copied into `os.environ` for Pydantic AI's Azure provider. |
| `AZURE_OPENAI_ENDPOINT` | str | unset | yes for `azure_openai` | |
| `AZURE_OPENAI_API_VERSION` | str | `2024-10-21` | no | Copied to `OPENAI_API_VERSION` if that is not set. |
| `OLLAMA_BASE_URL` | str | `http://localhost:11434` | no | The engine appends `/v1` (OpenAI-compatible API). |
| `ZTR_BROWSER` | enum | `chromium` | no | `chromium` \| `firefox` \| `webkit`. The **AI agent always uses Chromium**; this affects `run-scripts`. |
| `ZTR_BROWSER_CHANNEL` | str | unset | no | `chrome` \| `msedge`: use an installed browser instead of Playwright's Chromium. |
| `ZTR_HEADLESS` | bool | `true` | no | `--headed` overrides to false. |
| `ZTR_VIEWPORT_WIDTH` / `ZTR_VIEWPORT_HEIGHT` | int | `1366` / `768` | no | Browser viewport (also baked into generated scripts). |
| `ZTR_DEFAULT_TIMEOUT_MS` | int | `15000` | no | Playwright action/expect timeout (baked into scripts as `TIMEOUT_MS`). |
| `ZTR_NAVIGATION_TIMEOUT_MS` | int | `30000` | no | Navigation timeout (also a script runtime variable). |
| `ZTR_BASE_URL` | str | unset | no | Fallback application URL when the plan has none. |
| `ZTR_ALLOWED_DOMAINS` | csv | empty | no | Extra domains the agent may visit besides the application host (e.g. SSO). Wildcards like `*.example-cdn.com` are passed to browser-use. |
| `ZTR_MAX_AGENT_STEPS` | int | `15` | no | Max agent turns (LLM requests) per test step. |
| `ZTR_STEP_TIMEOUT_S` | int | `180` | no | Time limit per step; also the failure analyzer's LLM timeout. |
| `ZTR_TEST_CASE_TIMEOUT_S` | int | `1200` | no | Time limit per test case (AI execution). |
| `ZTR_CONTINUE_ON_FAILURE` | bool | `false` | no | false: stop a test case at its first failed step. |
| `ZTR_AI_MAX_ATTEMPTS` | int 1..10 | `1` | no | AI executions per test case. With `1`, a failed case is not repeated and the run moves on to the next case. |
| `ZTR_AUTO_RECOVERY` | bool | `true` | no | Recovery in the complete workflow (`run`). `run-scripts` only recovers with `--recover`. |
| `ZTR_MAX_RECOVERY_ATTEMPTS` | int 1..10 | `5` | no | Browser Use and script regeneration continue until the script passes, an application defect is confirmed, or this many attempts are used. |
| `ZTR_DOM_SNAPSHOTS` | bool | `true` | no | Per-step DOM snapshot files in `dom/` (`locators.json` is always written). |
| `ZTR_DOM_MAX_ELEMENTS` | int | `300` | no | Max interactive elements per snapshot. |
| `ZTR_SCRIPT_TIMEOUT_S` | int | `600` | no | Per-script limit; the pytest process tree is killed after it. |
| `ZTR_SCRIPT_AUTO_APPROVE` | bool | `true` | no | false: every script must be approved with `python main.py approve`. |
| `ZTR_SCRIPT_TRACE` | bool | `true` | no | Record a Playwright trace; kept (`trace.zip`) only on failure. |
| `ZTR_SCRIPT_PREFLIGHT` | bool | `true` | no | HTTP check that the application answers before a script; unreachable = BLOCKED. |
| `ZTR_TEST_PLANS_DIR` | path | `test_plans` | no | Where plan names are resolved. |
| `ZTR_OUTPUT_DIR` | path | `output` | no | Root of all output. |
| `ZTR_LOG_LEVEL` | str | `INFO` | no | Python logging level. |

### Read outside `Settings`

| Variable | Read by | Purpose |
|---|---|---|
| `ANONYMIZED_TELEMETRY` | browser-use; `browser_agent.py` does `os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")` | browser-use telemetry (includes visited URLs). Off unless explicitly `true`. |
| `ZTR_TESTDATA_<KEY>` | `test_plan/test_data.py` (`OVERRIDE_PREFIX`) | Overrides test data key `<KEY>`; nested keys use `_` (`users.admin.password` -> `ZTR_TESTDATA_USERS_ADMIN_PASSWORD`). Always sensitive. |
| Any variable referenced by a plan as `${NAME}` | `test_plan/normalizer.py`, `test_data.py` | E.g. `"password": "${APP_PASSWORD}"`. Missing = validation error. Values from the environment are treated as sensitive. |
| `ZTR_APP_URL`, `ZTR_RESULT_FILE`, `ZTR_ARTIFACTS_DIR`, `ZTR_TIMEOUT_MS`, `ZTR_NAVIGATION_TIMEOUT_MS`, `ZTR_HEADLESS`, `ZTR_BROWSER`, `ZTR_TRACE` | **generated scripts** (`codegen/render.py` template) | Set by `ScriptRunner` for each script process; can be set by hand when running a script directly. |
| `PYTHONDONTWRITEBYTECODE`, `PYTHONIOENCODING`, `PYTEST_DISABLE_PLUGIN_AUTOLOAD` | set by `execution/process.py` / `runner.py` for the pytest subprocess | No `.pyc` in script folders, UTF-8 output, no third-party pytest plugins. |
| `PLAYWRIGHT_BROWSERS_PATH` | Playwright | Only needed when the browsers are not in the default location (e.g. a sandboxed shell: set it to `%USERPROFILE%\AppData\Local\ms-playwright`). |
| `DEMO_PASSWORD` | `tests/demo_app/demo_plan.json` (`${DEMO_PASSWORD}`) | Only for the demo self-test; the demo app accepts the password hard-coded in `tests/demo_app/site/login.html` (test fixture, not a real secret). |

### Current local `.env` (names only)

The developer's `.env` sets only: `ZTR_LLM_PROVIDER`, `ZTR_LLM_MODEL`, `BROWSER_USE_API_KEY`,
`ANONYMIZED_TELEMETRY`. Values are deliberately not documented.

## `.env.example`

The file `.env.example` in the project root is the template (no secrets). Its content:

```dotenv
# Copy this file to .env and fill in the values you need. Blank values mean "not set".

# --- LLM provider ---
# One of: browser_use | openai | anthropic | google | azure_openai | ollama
ZTR_LLM_PROVIDER=browser_use
# browser_use: bu-4.0 | bu-4.0-mini | bu-4.0-pro | bu-fast. azure_openai: the deployment name.
ZTR_LLM_MODEL=bu-4.0
ZTR_LLM_TEMPERATURE=
ZTR_LLM_REASONING=
ZTR_LLM_BASE_URL=

# Only the key for the selected provider is required.
BROWSER_USE_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GOOGLE_API_KEY=
AZURE_OPENAI_API_KEY=
AZURE_OPENAI_ENDPOINT=
AZURE_OPENAI_API_VERSION=2024-10-21

# browser-use telemetry includes the URLs visited; keep it off.
ANONYMIZED_TELEMETRY=false
OLLAMA_BASE_URL=http://localhost:11434

# --- Browser (the AI agent requires chromium) ---
ZTR_BROWSER=chromium
ZTR_BROWSER_CHANNEL=
ZTR_HEADLESS=true
ZTR_VIEWPORT_WIDTH=1366
ZTR_VIEWPORT_HEIGHT=768
ZTR_DEFAULT_TIMEOUT_MS=15000
ZTR_NAVIGATION_TIMEOUT_MS=30000
ZTR_BASE_URL=
ZTR_ALLOWED_DOMAINS=

# --- Test plans and test data ---
ZTR_TEST_PLANS_DIR=test_plans
# ZTR_TESTDATA_PASSWORD=
# APP_PASSWORD=

# --- Execution limits ---
ZTR_MAX_AGENT_STEPS=15
ZTR_STEP_TIMEOUT_S=180
ZTR_TEST_CASE_TIMEOUT_S=1200
ZTR_CONTINUE_ON_FAILURE=false

# --- Recovery (complete workflow; run-scripts only with --recover) ---
ZTR_AUTO_RECOVERY=true
ZTR_MAX_RECOVERY_ATTEMPTS=2

# --- DOM capture ---
ZTR_DOM_SNAPSHOTS=true
ZTR_DOM_MAX_ELEMENTS=300

# --- Playwright execution of generated scripts ---
ZTR_SCRIPT_TIMEOUT_S=600
ZTR_SCRIPT_AUTO_APPROVE=true
ZTR_SCRIPT_TRACE=true
ZTR_SCRIPT_PREFLIGHT=true

# --- Output ---
ZTR_OUTPUT_DIR=output
ZTR_LOG_LEVEL=INFO
```

(The real file has longer comments; the verbatim copy is in [source/01-root.md](source/01-root.md).)

## Config files

| File | Purpose |
|---|---|
| `.env` | Local settings and secrets. Git-ignored. |
| `.env.example` | Template, committed. |
| `pytest.ini` | `[pytest]` `testpaths = tests`, `python_classes =` (empty, so model classes named `Test*` are not collected), `markers = browser: launches a real browser (requires 'playwright install chromium')`. |
| `output/script_runs/<run>/<plan>/<case>/pytest.ini` | Private ini generated per script run (isolation from the project's `pytest.ini`). |
| `requirements.txt` | Minimum versions (see [Tech stack](01-overview.md#2-tech-stack)). |

## Environment differences (local / CI / production)

There are no environment profiles in the code. The same variables are used everywhere. Recommended values:

| Setting | Local development | CI / scheduled regression | Notes |
|---|---|---|---|
| `ZTR_HEADLESS` | `false` (or `--headed`) while debugging | `true` | |
| Command | `python main.py --plan X --headed` | `python main.py run-scripts X` | CI should not need an LLM. |
| `ZTR_AUTO_RECOVERY` | `true` | `false` (deterministic) | |
| `ZTR_SCRIPT_AUTO_APPROVE` | `true` | `false` if scripts must be human-reviewed | |
| `ZTR_OUTPUT_DIR` | `output` | a workspace folder archived as a build artifact | |
| Secrets | `.env` | CI secret store mapped to env vars | Never commit `.env`. |
