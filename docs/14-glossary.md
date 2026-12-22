# 16. Glossary and Conventions

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## Glossary

| Term | Meaning in this project |
|---|---|
| **Zero Touch** | The existing product that writes test plans. This engine is separate and must not touch Zero Touch's frontend or backend. |
| **Test plan** | Input file (`.json`, `.txt`, `.md`) from Zero Touch; the single source of truth; never modified. Normalized to `TestPlan`. |
| **Suite / plan ID** | `TestPlan.suite.id` (e.g. `AI-Chatbot-Eval-001`, `TP-0001`, `DEMO-SELFTEST`). Folder names use `safe_name(plan_id)`. |
| **Test case** | `TestCase`, ID e.g. `S1-TC1`. Selected with `--case`. |
| **Step** | `TestStep`, ID e.g. `S1`...`Sn`. `START` (open the app) and `EXPECTED` (case-level expected results) are pseudo-steps in scripts and reports. |
| **Expected result** | Plan text a step or case must satisfy. Never changed or weakened by the engine. |
| **AI execution** | The browser-use agent performing a case step by step (`execute`, or stage 3 of `run`). |
| **Agent cell** | A block of Python code the browser-use agent ran in the browser, with its output (`AgentCell`). |
| **StepReport** | The agent's structured answer per step (status, actions, elements, checks, actual result). |
| **Engine check** | Playwright cross-check of `assert_url`/`assert_text` after the agent claims success. |
| **Recorder / `recorder.js`** | In-page script reporting user events to the engine via the `__ztrRecord` binding. |
| **Trusted / untrusted event** | `event.isTrusted`: true for real (CDP) input; false for events created by page JavaScript. |
| **Interaction** | Grouped events on one element in one step (click, fill, select, ...). |
| **Element ref** | `E1`, `E2`, ...: key of an element in `locators.json`. |
| **Locator candidate** | One way to find an element (role, label, placeholder, test_id, css, xpath), with in-page match count. |
| **Recommended locator** | The first unique and stable candidate by priority. `needs_review` if none is both. |
| **DOM snapshot** | Per-step page state: interactive elements and ARIA snapshot, never field values. |
| **Fingerprint** | `case_fingerprint`: 16-hex sha256 of a case as written (secrets masked, URL excluded). Detects plan changes. |
| **Generated script** | `test_<case>_vNNN.py`: plain Playwright (sync API) + pytest; runs with no AI. |
| **Manifest** | `manifest.json` next to a case's scripts: every version, approvals, executions, withdrawals. |
| **Version** | Script version number; append-only. `latest` is the newest not-withdrawn version. |
| **Unchanged** | Regeneration produced identical content; the run is recorded in `confirmed_by_runs`, with no new file. |
| **Review required** | The generator left warnings (e.g. an unasserted expected result); needs `approve`. |
| **Approval** | `ScriptApproval` (who, when, note); automatic when nothing needs review and `ZTR_SCRIPT_AUTO_APPROVE=true`. |
| **Withdrawn** | A version kept in the history but never executed (e.g. a failed correction). |
| **Reproduction** | Whether the script's steps passed as they did in the AI execution it came from. |
| **Preflight** | (1) The HTTP check that the app answers before a script runs. (2) The Browser Use key/model check before an AI run. |
| **Failure classification** | `locator_change`, `timing`, `browser_state` (the automation issues), `application_defect`, `test_data`, `environment`, `unknown`. |
| **Signals** | Deterministic hints derived from the error and page state (`rule_signals`). |
| **Recovery / self-healing** | Analysis + AI re-execution + corrected script, at most 2 attempts. Never hides defects. |
| **Investigation brief** | The text added to the agent's instructions during recovery about the failed step. |
| **Pipeline / controller** | `RegressionPipeline`: the 11 stages of `run`. |
| **Stage** | One of `PipelineStage` (`plan_reading` ... `final_result`), recorded as a `StageRecord`. |
| **Run ID** | `YYYYMMDD-HHMMSS-xxxx` (local time); recovery IDs are `rec-<run_id>`. |
| **AI-only** | `run --ai-only`: stop after AI execution; for expected results only an AI can judge. |
| **BLOCKED** | Could not run (invalid plan, approval, missing data, unreachable app, stale script). |
| **NEEDS_REVIEW** | No trustworthy verdict; a person must look. |
| **RECOVERED** | The original script failed for an automation reason; a validated corrected version passed. |

## Naming and code conventions

| Topic | Convention |
|---|---|
| Language | Python 3.11 syntax (`X | None`, `list[str]`), type hints everywhere, dataclasses for internal structs, Pydantic models for anything persisted |
| Modules | snake_case files; one responsibility per module; packages re-export their public API in `__init__.py` with `__all__` |
| Classes | PascalCase; enums inherit `(str, Enum)` so they serialize as strings |
| Status values | AI `Status` is lowercase (`passed`); script, recovery, stage and case statuses are UPPERCASE (`PASSED`) |
| Constants | UPPER_SNAKE at module top (`MAX_RECOVERY_ATTEMPTS`, `HARD_TIMEOUT_GRACE_S`); units in the name (`_S`, `_MS`) |
| Environment variables | Engine settings are prefixed `ZTR_`; provider keys keep the provider's standard names |
| Time | UTC everywhere in data (`utc_now()`); local time only in run IDs and Excel display |
| Files | JSON via `utils.write_json` (atomic, UTF-8, indent 2); folder names via `safe_name()`; script names via `slug()` |
| Docstrings | Module docstrings explain the "why" and the rules. Inline comments are rare and state constraints only. |
| Error handling | Domain exceptions (`TestPlanReadError`, `LLMConfigurationError`, `ScriptBlocked`, `GenerationError`, `AnalysisError`); a per-case error boundary in the pipeline; never fail a run for a convenience output (Excel, status file) |
| Imports | Heavy imports (browser-use, playwright) are inside the functions that need them in `main.py`/`pipeline.py`, so `validate`/`inspect` start fast |
| Tests | pytest functions (no classes; `python_classes =` is empty); the scripted LLM instead of mocks; the real browser against the local demo app |

## Git workflow

UNKNOWN / NEEDS CONFIRMATION. The project has no repository of its own and no branch or commit conventions are
recorded. Recommended: a dedicated repository, `main` as the default branch, short-lived feature branches, PR
review, and generated scripts committed only through a reviewed PR.
