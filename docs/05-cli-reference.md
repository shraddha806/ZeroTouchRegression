# 7. Backend / API (the CLI)

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## 7. Backend / API

**There is no HTTP API.** The engine exposes no server, routes, middleware or authentication. Its interface is:

1. the **command-line interface** `python main.py <command>` (this page);
2. the **file contract**: test plans in, JSON reports out (see [Data layer](04-data-layer.md));
3. the **Python API** of the packages (classes listed at the end of this page) used by `main.py` and the tests.

`main.py` is the program's entry point (`prog="ztr"`). It runs `load_dotenv()`, parses the arguments, configures
logging from `ZTR_LOG_LEVEL`, then dispatches through the `COMMANDS` dict. **If the first argument is not a
command, `run` is inserted.** So `python main.py --plan X` is the same as `python main.py run --plan X`.

### Common plan arguments (`add_plan_arguments`)

Used by `validate`, `inspect`, `execute`, `generate`, `run`, `history`, `run-scripts`, `recover` and `approve`.

| Argument | Meaning |
|---|---|
| `PLAN` (positional, optional) | A plan file, a plan name inside `ZTR_TEST_PLANS_DIR` (the extension may be omitted: `DeepAI` finds `DeepAI.txt`), or a directory. Default: the whole plans directory. |
| `--case ID` (repeatable) | Only these test case IDs. Matching is case-insensitive, and an unknown ID is an error. |
| `--tag TAG` (repeatable) | Only test cases that have one of these tags. |

### Commands

| Command | Arguments | Uses the LLM | What it does | Exit 0 when |
|---|---|---|---|---|
| `validate` | plan args | no | Reads and validates plans; prints errors and warnings. | all plans readable and valid |
| `inspect` | plan args, `--format text\|json\|prompt` | no | Shows the parsed plan (secrets masked), its normalized JSON, or the AI agent prompt per test case. | all plans readable |
| `execute` | plan args, `--headed`, `--no-scripts` | **yes** | Validates, then the AI agent executes each case, and a script is generated for each passed case (unless `--no-scripts`). | every case `passed` |
| `generate` | plan args, `--run RUN_ID` | no | Generates scripts from earlier AI executions (default: the most recent run of each case). | every case `generated` or `unchanged` |
| `run` (default) | plan args, `--plan PLAN`, `--headed`, `--browser chromium\|firefox\|webkit`, `--app-url URL`, `--no-recover`, `--ai-only` | **yes** | The complete 11-stage workflow (`RegressionPipeline`). Writes `regression_<run>.json/.xlsx`. | at least one case, all `PASSED`/`RECOVERED`, no plan error |
| `run-scripts` (alias `rerun`) | plan args, `--headed`, `--browser`, `--app-url`, `--recover` (hidden: `--no-recover`) | only with `--recover` | Validates, then runs the approved generated scripts with pytest. Writes `playwright_<run>_<plan>.json` and `playwright_<run>.xlsx`. | every case `PASSED` (or RECOVERED with `--recover`) and at least one case |
| `recover` | plan args, `--report FILE`, `--headed`, `--app-url` | **yes** | Recovery for the FAILED/ERROR cases of a Playwright report (default: the newest `playwright_*_<plan>.json`). | every recovered case `RECOVERED` |
| `approve` | plan args, `--case`/`--tag`/`--all` (one is required), `--by NAME`, `--note TEXT` | no | Approves the latest version of each selected case's script. Refuses missing or edited files and stale fingerprints. | all approved |
| `excel` | `[SOURCE]` | no | Rewrites the Excel sheet from `regression_<run>.json`, `pipeline/<run>/status.json` (works during a run) or `playwright_<run>_<plan>.json`. Default: the newest regression/status file. | always (1 if nothing found) |
| `history` | plan args, `--limit N` (default 10) | no | Prints the history per test case, newest first. | always |
| `config` | none | no | Prints the effective settings; `*key*`/`*secret*` fields show as `****`. | always |
| `--version` | | | Prints `ztr 0.1.0`. | |

### Exit codes

| Code | Constant | Meaning |
|---|---|---|
| 0 | `EXIT_OK` | Success, as defined per command above |
| 1 | `EXIT_FAILED` | Failures, an invalid or unreadable plan, an unknown test case, or an LLM configuration error |
| 2 | `EXIT_NOT_IMPLEMENTED` | A command raised `NotImplementedError`. No command does today; this is legacy. |

`argparse` errors (an unknown option, for example) exit with code 2 as well. That is argparse's standard behaviour.

### Error handling

| Error | Where | Result |
|---|---|---|
| `TestPlanReadError` (missing file, bad JSON, unsupported suffix) | reader | `[ERROR] ...`, exit 1 |
| `TestCaseSelectionError` (unknown `--case`) | `TestPlan.select` | `[ERROR] ...`, exit 1 |
| Validation errors | `load_valid_plans` | `Aborting: fix the errors above before running.`, exit 1 (in `run`, the plan's cases become BLOCKED instead) |
| `LLMConfigurationError` (missing key, bad model, failed preflight) | `create_llm` | `[ERROR] ...`, exit 1. In `run-scripts --recover`, recovery is skipped and the failures stay as reported. |
| Unexpected exception inside a test case | `RegressionPipeline._run_case` | That case becomes `ERROR`. The traceback (redacted) goes to `pipeline/<run>/<plan>/<case>/error.log`, and the next case runs. |
| Excel file locked by Excel | `_write_excel`, `save_script_excel`, `cmd_excel` | Saved as `<name>_HHMMSS.xlsx` (run-scripts uses `<name>__HHMMSS.xlsx`), with a warning |

### Typical sessions

```powershell
# 1. Check the plan
python main.py validate DeepAI
python main.py inspect DeepAI --format prompt

# 2. First time: AI execution + script generation + Playwright run (+ recovery)
python main.py --plan DeepAI --headed
python main.py --plan DeepAI --case S1-TC1 --no-recover

# 3. Every regression afterwards: no AI
python main.py run-scripts DeepAI
python main.py run-scripts DeepAI --app-url https://staging.example.com

# 4. Investigate failures with the AI (optional)
python main.py recover DeepAI

# 5. Manual approval when ZTR_SCRIPT_AUTO_APPROVE=false or a script is review_required
python main.py approve DeepAI --case S1-TC1 --by "QA Lead" --note "reviewed assertions"

# Results
python main.py excel
python main.py history DeepAI
```

### Python API (for embedding and tests)

| Class / function | Module | Key methods |
|---|---|---|
| `Settings`, `get_settings()` | `config.py` | output-dir properties, `ensure_output_dirs()` |
| `TestPlanReader(settings, env=None)` | `test_plan/reader.py` | `discover(source)`, `read(path)`, `read_all(source)` |
| `TestPlanValidator()` | `test_plan/validator.py` | `validate(plan) -> ValidationResult` (`is_valid`, `errors`, `warnings`, `issues`) |
| `select_test_cases(plans, case_ids, tags)` | `test_plan/selection.py` | |
| `build_agent_task(plan, case)` | `test_plan/agent_task.py` | `AgentTask.prompt()`, `sensitive_data_for_agent()` |
| `create_llm(settings)`, `describe_llm(settings)` | `agent/llm_provider.py` | |
| `AIBrowserAgent(settings, llm, run_id, on_step_update=None)` | `agent/browser_agent.py` | `await execute(plan, case, investigation=None) -> TestCaseResult` |
| `PlaywrightScriptGenerator(settings)` | `codegen/script_generator.py` | `generate(plan, case, case_dir, execution=None, recovery=None) -> GenerationResult` |
| `find_case_dir(runs_dir, plan_id, case_id, run_id=None)` | `codegen/script_generator.py` | |
| `ScriptRegistry(scripts_dir)` | `codegen/registry.py` | `manifest`, `existing`, `add`, `confirm`, `approve`, `withdraw`, `record_execution` |
| `ScriptRunner(settings, run_id, app_url=None, environ=None, on_case_done=None)` | `execution/runner.py` | `run_plan(plan) -> ScriptRunReport`, `run_case(plan, case, require_approval=True)`, `report(plan, results, started)` |
| `ScriptCatalog(registry, auto_approve, environ)` | `execution/catalog.py` | `approved_script(plan, case, require_approval=True)` (raises `ScriptBlocked` / `ScriptInvalid`) |
| `FailureAnalyzer(llm, timeout_s)` | `analysis/failure_analyzer.py` | `await analyze(evidence)`; `collect_evidence(...)` |
| `RecoveryEngine(settings, llm, recovery_id, environ, app_url, on_progress, agent_factory, analyzer)` | `recovery/ai_recovery.py` | `await recover_plan(plan, failures, source_report)`, `await recover_case(...)` |
| `RegressionPipeline(settings, llm, run_id, *, environ, app_url, recover, ai_only, llm_name, options, agent, on_progress, on_step_update, on_script_done, on_recovery_done)` | `pipeline.py` | `await run(source, case_ids, tags) -> RegressionReport`, `write_report()` |
| `Reporter(settings)` | `reporting/reporter.py` | `write_json(report)`, `print_*` |
| `write_excel(report, path)`, `write_script_excel(run_id, reports, path)` | `reporting/excel.py` | |
| `ExecutionHistory(history_dir)` | `history.py` | `append(entry)`, `entries(plan_id=None, case_id=None)`, `last_status(plan_id, case_id)` |

Section 8 (Frontend) is in [06-frontend.md](06-frontend.md).
