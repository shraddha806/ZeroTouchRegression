# AI_CONTEXT - Zero Touch Regression Engine (one page)

Full documentation: [PROJECT_BLUEPRINT.md](PROJECT_BLUEPRINT.md), with chapters in `docs/` and the verbatim
source in `docs/source/`.

**What it is.** A terminal-only Python 3.11 tool that turns **Zero Touch** test plans (`.json`, or Zero Touch
`.txt`/`.md`) into regression tests:

1. An AI browser agent executes each test case exactly as written. It uses browser-use 1.0.12 and an LLM, by
   default the Browser Use gateway with `bu-4.0`, driving local Chromium.
2. While the agent works, the engine records DOM snapshots and verified Playwright locators.
3. For each case that passed, the engine generates a versioned Playwright (Python) script.
4. Later runs execute those scripts with pytest and **no AI**.
5. When a script fails, optional AI recovery fixes **automation issues only**: a locator change, timing, or
   browser state. Application defects are reported as FAILED and never "healed".

**Rules (do not break).**

- Do not touch the Zero Touch app (frontend or backend).
- No frontend.
- Never generate, modify or extend test plans; the plan is the single source of truth.
- Never invent test cases or weaken expected results.
- Secrets come only from environment variables (`.env`, `ZTR_TESTDATA_<NAME>`).
- Never capture or print passwords, tokens or API keys.

**Stack.** Python 3.11.9, playwright 1.65.3 (Chromium 1255), browser-use **1.0.12** (needs 1.x, although
`requirements.txt` says `>=0.7.0`), pydantic 2.14.3, pydantic-settings 2.16.4, openpyxl 3.1.5, python-dotenv
1.2.4, pytest 9.2.0. There is no database, server, Docker or CI. All state is files under `output/`.

**Layout.** The entry point is `main.py` (the CLI). The engine lives in `regression_engine/`, which contains:

| Path | Role |
|---|---|
| `pipeline.py` | The 11-stage controller |
| `config.py` | Settings, read from `ZTR_*` variables |
| `models.py` | All schemas |
| `test_plan/` | Read, normalize and validate plans |
| `agent/` | browser-use agent, LLM provider, prompts, recorder |
| `dom/`, `locators/` | Snapshots and ranked, verified locators |
| `codegen/` | Script generator, registry, approval |
| `execution/` | pytest subprocess runner |
| `analysis/`, `recovery/` | Failure classification and AI self-healing |
| `reporting/` | JSON, terminal and Excel output |
| `redaction.py`, `history.py` | Secret redaction and the execution history |

`tests/` holds 64 tests, the demo app and fixtures. Plans live in `test_plans/`.

**Commands** (PowerShell, from the project root with `.venv` active):

```powershell
python main.py validate DeepAI                 # check a plan (no LLM)
python main.py inspect DeepAI --format prompt  # what the agent will be told
python main.py --plan DeepAI --headed          # full workflow: AI run -> scripts -> Playwright -> recovery
python main.py run-scripts DeepAI              # regression without AI (add --recover to self-heal)
python main.py recover DeepAI                  # AI recovery for the latest failed report
python main.py approve DeepAI --case S1-TC1 --by "QA Lead"
python main.py excel; python main.py history DeepAI; python main.py config
python -m pytest -q                            # 64 tests, no LLM needed (Chromium required)
```

Exit codes: 0 means OK, 1 means failures or errors, and 2 is an argparse error.

**Verdicts.** `PASSED`, `RECOVERED`, `FAILED` (a confirmed defect or a failed assertion), `NEEDS_REVIEW`,
`BLOCKED` (not executed: an invalid plan, no approved script, or an unreachable app), and `ERROR` (could not
complete). Results go to `output/reports/regression_<run>.json/.xlsx` or
`playwright_<run>_<plan>.json/.xlsx`. Live progress is in `output/pipeline/<run>/status.json`.

**Key configuration.**

- LLM: `ZTR_LLM_PROVIDER` (`browser_use` | `openai` | `anthropic` | `google` | `azure_openai` | `ollama`),
  `ZTR_LLM_MODEL`, and the provider key.
- App and browser: `ZTR_BASE_URL`, `ZTR_BROWSER`, `ZTR_HEADLESS`.
- Behaviour: `ZTR_AUTO_RECOVERY` (default true, affects `run` only), `ZTR_SCRIPT_AUTO_APPROVE`,
  `ZTR_OUTPUT_DIR`.
- All variables are listed in `.env.example` (placeholders only).

**Gotchas.**

- Always install `browser-use==1.0.12`.
- The AI agent supports Chromium only.
- `run` calls the LLM for recovery by default.
- Chatbot answers vary between runs, so recorded fact assertions can fail; use `--ai-only` for those plans.
- Scripts never overwrite each other (`_v001`, `_v002`, ...). A hand-edited script is BLOCKED (its hash no
  longer matches the manifest), so restore or regenerate it. A plan change also blocks stale scripts through the
  fingerprint check.
- `-m "not browser"` is not a fast filter: several unmarked tests launch Chromium.
- DeepAI TC2 to TC5 have no scripts. The plan's "record the exact completion timestamp" requirement is
  unresolved and waiting on an owner decision.

**Security.**

- The project folder is inside a git repo rooted at the user's home folder, not a repo of its own; check before
  committing.
- `.env` holds a real API key: never print it, and rotate it.
- Screenshots and traces can show page content.
- No dependency scan has been run.
