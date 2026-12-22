# 3. Architecture and 4. Folder Structure

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## 3. Architecture

### Architectural style

A **single-process command-line application** organised as a pipeline of independent Python packages. Every
package communicates through **Pydantic models** (`regression_engine/models.py`) that are also persisted as JSON
files. There is no server, no database and no message queue. Concurrency is limited to:

- `asyncio` for the AI agent (Browser Use is async);
- one **pytest subprocess per generated script** (isolation, kill-on-timeout);
- a background thread for the test-only demo web server.

### Component diagram

```mermaid
flowchart TB
    subgraph CLI["main.py (argparse CLI)"]
        cmds["validate | inspect | execute | generate | run | run-scripts | recover | approve | excel | history | config"]
    end

    subgraph TP["test_plan/"]
        reader[TestPlanReader] --> normalizer[normalize_plan / text_plan.parse_text_plan]
        normalizer --> testdata[TestDataResolver]
        validator[TestPlanValidator]
        selection[select_test_cases]
        fingerprint[case_fingerprint]
        agenttask[build_agent_task]
    end

    subgraph AG["agent/"]
        llm[create_llm] --> bagent[AIBrowserAgent]
        session[ControlledBrowserSession] --> bagent
        prompts[prompts: RULES, StepReport] --> bagent
        recorder[ExecutionRecorder] --> bagent
    end

    subgraph DL["dom/ + locators/"]
        capture[DomCapture + recorder.js] --> manager[LocatorManager]
        identifier[candidates_for / rank] --> manager
        store[ElementStore E1, E2, ...] --> manager
    end

    subgraph CG["codegen/"]
        gen[PlaywrightScriptGenerator] --> steps[steps.py]
        gen --> asserts[assertions.py]
        gen --> render[render.py]
        gen --> registry[ScriptRegistry]
    end

    subgraph EX["execution/"]
        catalog[ScriptCatalog] --> runner[ScriptRunner]
        process[run_pytest / kill tree] --> runner
        results[classify / build_steps] --> runner
    end

    subgraph RC["analysis/ + recovery/"]
        analyzer[FailureAnalyzer] --> recovery[RecoveryEngine]
    end

    subgraph RP["reporting/ + history.py"]
        reporter[Reporter JSON + terminal]
        excel[write_excel / write_script_excel]
        history[ExecutionHistory JSONL]
    end

    pipeline["pipeline.py<br/>RegressionPipeline"]

    CLI --> TP
    CLI --> pipeline
    CLI --> EX
    CLI --> RC
    pipeline --> TP & AG & CG & EX & RC & RP
    bagent --> DL
    recovery --> bagent
    recovery --> gen
    recovery --> runner
    runner --> scripts[("output/generated_scripts")]
    gen --> scripts
```

### The complete workflow (`python main.py --plan <plan>`)

`RegressionPipeline.run()` executes 2 plan-level and 9 case-level stages (`PipelineStage` enum). Each stage is
recorded (`StageRecord`: status, start/finish, duration, summary, details, artifacts) and the live status is
rewritten to `output/pipeline/<run_id>/status.json` after every stage.

```mermaid
flowchart TD
    A1[1. plan_reading<br/>hash + byte copy of the plan] --> A2{2. plan_validation}
    A2 -- errors --> BL[all cases BLOCKED]
    A2 -- valid --> C3[3. ai_execution<br/>AI agent runs the case step by step]
    C3 --> C4[4. dom_capture<br/>snapshot per step]
    C4 --> C5[5. locator_identification<br/>locators.json]
    C5 --> Q1{AI result PASSED?}
    Q1 -- FAILED --> F1[case FAILED, no script]
    Q1 -- SKIPPED --> F2[case BLOCKED]
    Q1 -- ERROR --> F3[case ERROR]
    Q1 -- yes, --ai-only --> P0[case PASSED, stop]
    Q1 -- yes --> C6{6. script_generation}
    C6 -- not generated --> NR1[NEEDS_REVIEW]
    C6 -- generated / unchanged --> C7{7. script_validation<br/>approved, hash, fingerprint,<br/>test data, compiles}
    C7 -- blocked --> BL2[BLOCKED]
    C7 -- invalid --> ER2[ERROR]
    C7 -- ok --> C8{8. playwright_execution<br/>pytest subprocess}
    C8 -- PASSED --> PASS[PASSED]
    C8 -- BLOCKED --> BL3[BLOCKED]
    C8 -- FAILED / ERROR --> C9[9. failure_classification<br/>rule-based suspected cause]
    C9 --> Q2{recovery on?}
    Q2 -- no --> FE[FAILED or ERROR]
    Q2 -- yes --> C10[10. ai_recovery<br/>max 2 attempts]
    C10 --> R1[RECOVERED / FAILED / NEEDS_REVIEW]
    PASS & FE & R1 & F1 & F2 & F3 & NR1 & BL2 & ER2 & BL3 & P0 --> C11[11. final_result<br/>history line + Excel + status.json]
```

### AI execution of one test case (sequence)

```mermaid
sequenceDiagram
    participant P as Pipeline / execute
    participant BA as AIBrowserAgent
    participant BS as ControlledBrowserSession (Playwright, CDP port)
    participant BU as browser-use Agent
    participant LLM as LLM provider
    participant DC as DomCapture + recorder.js

    P->>BA: execute(plan, case)
    BA->>BS: launch Chromium (temp profile, --remote-debugging-port)
    BA->>DC: install binding __ztrRecord + init script
    BA->>BS: page.goto(application_url)
    loop every step
        alt navigate step
            BA->>BS: engine performs page.goto itself
        else other step
            BA->>BU: first step: Agent(step_task, Browser(cdp_url), StepReport schema, sensitive_data)<br/>later steps: agent.add_new_task(step_task)
            BU->>LLM: screenshots + DOM + task
            LLM-->>BU: python cells (click, type_text, type_secret, js, ...)
            BU->>BS: CDP actions on the real page
            DC-->>BA: page events (trusted / untrusted) via __ztrRecord
            BU-->>BA: StepReport (status, actions, elements, checks, actual_result)
        end
        BA->>BA: engine cross-checks assert_url / assert_text
        BA->>DC: snapshot (no input values) + verify locator candidates
        BA->>BA: ExecutionRecorder rewrites execution.json
    end
    BA->>BU: verification task for case-level expected results
    BA-->>P: TestCaseResult (+ locators.json, dom/, screenshots/)
```

### AI recovery of one failed script

```mermaid
flowchart TD
    F[Script FAILED or ERROR] --> PR[Preserve original artifacts<br/>original_failure/]
    PR --> EV[collect_evidence + rule_signals]
    EV --> AN[FailureAnalyzer: LLM classifies<br/>locator_change / timing / browser_state /<br/>application_defect / test_data / environment / unknown]
    AN --> INV[AI agent re-executes the case<br/>with an investigation brief]
    INV --> Q1{agent result}
    Q1 -- ERROR / no result --> NEXT[next attempt or NEEDS_REVIEW]
    Q1 -- FAILED and expected result not met<br/>or analysis says defect --> DEF[FAILED: application defect<br/>script unchanged]
    Q1 -- FAILED otherwise --> NR[NEEDS_REVIEW]
    Q1 -- PASSED --> GEN[Generate corrected version from<br/>the agent's new evidence]
    GEN --> Q2{same steps as before?}
    Q2 -- yes --> RR[re-run same script: PASSED = timing,<br/>else NEEDS_REVIEW]
    Q2 -- no --> W{weakens assertions or<br/>changes expected results?}
    W -- yes --> WD[withdraw version, NEEDS_REVIEW]
    W -- no --> RUN[run corrected script]
    RUN -- fails --> WD2[withdraw version, next attempt]
    RUN -- passes, all expected results validated,<br/>approved --> REC[RECOVERED]
```

### Data flow between files

```mermaid
flowchart LR
    plan["test_plans/*.json|txt|md"] -->|read, never modified| run["output/runs/RUN/CASE/<br/>execution.json, locators.json,<br/>dom/*.json, screenshots/*.png"]
    run -->|generate| gs["output/generated_scripts/PLAN/CASE/<br/>manifest.json, test_case_v00N.py<br/>+ index.json"]
    gs -->|run-scripts| sr["output/script_runs/RUN/PLAN/CASE/<br/>execution.log, result.json, junit.xml,<br/>failure png/dom, trace.zip"]
    sr --> rep["output/reports/<br/>playwright_RUN_PLAN.json + .xlsx"]
    sr -->|recover| rc["output/recovery/REC/PLAN/CASE/<br/>original_failure/, attempt_N/"]
    rc --> rep2["output/reports/recovery_REC_PLAN.json"]
    run & sr & rc --> reg["output/reports/regression_RUN.json + .xlsx<br/>output/pipeline/RUN/status.json"]
    reg --> hist["output/history/executions.jsonl"]
```

### Key design decisions

| Decision | Why (from code/docstrings) |
|---|---|
| AI runs once; Playwright scripts run every time | Cost and determinism. `run-scripts` needs no LLM unless `--recover`. |
| One agent task per **step** (not per test case) | The agent must not skip, merge or invent steps; each step returns a structured `StepReport`. |
| Engine performs `navigate` steps itself | Navigation is deterministic; saves LLM calls. |
| Scripts generated **only** from a fully passed AI execution whose plan fingerprint matches the current plan | Scripts must reproduce verified behaviour, not guesses. |
| Assertions derived from the plan's expected results and grounded in DOM snapshots | Expected results are the source of truth; assertions must be verifiable on the page. |
| Script versions are append-only (`test_<case>_v001.py`, `v002`...), with sha256 of the file and of the body | History and tamper detection; the runner refuses modified scripts. |
| Each script in its own pytest process with a private `pytest.ini` | Isolation; kill the whole process tree on timeout; no plugin interference. |
| Recovery never changes a script because of the AI analysis alone; it needs the AI agent to pass and the corrected script to pass and assert every expected result | Never hide application defects; never weaken a test. |
| Max 2 recovery attempts (`MAX_RECOVERY_ATTEMPTS = 2`) | Bounded cost. |
| Secrets only as `<secret:key>` in prompts, `SecretStr` in models, `****` in outputs | Requirement: do not capture passwords or tokens. |

## 4. Folder Structure

Line counts are non-blank lines.

```text
Zero_Touch_Regression/
├── main.py                         (568) CLI entry point: argparse, 11 commands, exit codes, run IDs
├── requirements.txt                (12)  minimum versions of the 7 direct dependencies (no lockfile)
├── pytest.ini                      (6)   testpaths=tests, python_classes= (empty), marker "browser"
├── .gitignore                            __pycache__/, *.py[cod], .venv/, venv/, .env, output/*, !output/.gitkeep
├── .env.example                          template of every setting (no secrets)
├── .env                                  LOCAL ONLY, git-ignored: real provider key(s). Never commit or print.
├── README.md                       (772) user guide (commands, plan format, report format)
├── PROJECT_BLUEPRINT.md                  this documentation set's index
├── AI_CONTEXT.md                         one-page summary for AI assistants
├── docs/                                 this documentation set
│   ├── 01-overview.md ... 14-glossary.md
│   ├── build_source_appendix.py          regenerates docs/source/ from the real files
│   └── source/                           verbatim source of every project file (generated)
├── regression_engine/
│   ├── __init__.py                 (5)   __version__ = "0.1.0"
│   ├── config.py                   (104) Settings (pydantic-settings), enums LLMProvider/BrowserType, output dirs
│   ├── models.py                   (789) ALL data contracts (plan, locators, execution, scripts, recovery, pipeline)
│   ├── pipeline.py                 (579) RegressionPipeline: the 11-stage controller
│   ├── history.py                  (37)  ExecutionHistory: output/history/executions.jsonl
│   ├── redaction.py                (23)  Redactor: replaces secret values with ****
│   ├── utils.py                    (20)  utc_now, duration_ms, safe_name, text_sha256, atomic write_json
│   ├── test_plan/
│   │   ├── reader.py               (93)  TestPlanReader: discover/read/read_all; resolves names and suffixes
│   │   ├── normalizer.py           (278) key aliasing, action aliases, ${VAR} -> {{VAR}} test data
│   │   ├── text_plan.py            (142) parser for the Zero Touch markdown/text export
│   │   ├── validator.py            (135) errors and warnings (ValidationResult)
│   │   ├── test_data.py            (89)  TestDataResolver: ${VAR}, ZTR_TESTDATA_*, {{placeholders}}, sensitivity
│   │   ├── agent_task.py           (119) AgentTask / build_agent_task: per-case task with <secret:key>
│   │   ├── selection.py            (25)  select_test_cases(--case, --tag)
│   │   └── fingerprint.py          (25)  case_fingerprint: sha256[:16] of the case (secrets masked, URL excluded)
│   ├── agent/
│   │   ├── browser_agent.py        (494) AIBrowserAgent: per-step browser-use tasks, checks, verification
│   │   ├── browser_session.py      (218) ControlledBrowserSession: Playwright Chromium with CDP port, events
│   │   ├── llm_provider.py         (65)  create_llm / describe_llm / LLMConfigurationError
│   │   ├── prompts.py              (119) StepReport schema, RULES, step_task, verification_task
│   │   └── recorder.py             (81)  ExecutionRecorder: rewrites execution.json, case status
│   ├── dom/
│   │   ├── recorder.js             (394) in-page recorder: events -> __ztrRecord; window.__ztr helpers
│   │   ├── capture.py              (122) DomCapture: install, snapshot, verify locator candidates
│   │   ├── interactions.py         (89)  group_events, infer_action
│   │   └── sanitize.py             (71)  strip field values, sanitize URLs/ARIA/data
│   ├── locators/
│   │   ├── identifier.py           (130) candidate locators and ranking (role > label > placeholder > test_id > css > xpath)
│   │   ├── manager.py              (178) LocatorManager: step records, elements, reported actions
│   │   └── store.py                (56)  ElementStore: stable element refs E1, E2, ...
│   ├── codegen/
│   │   ├── script_generator.py     (248) PlaywrightScriptGenerator.generate, eligibility, header
│   │   ├── steps.py                (344) Playwright code per step from recorded interactions
│   │   ├── assertions.py           (323) assertions from expected results (text, facts, dates, title, URL)
│   │   ├── render.py               (303) script template (IMPORTS, RUNTIME), render_body, ScriptParts hashes
│   │   ├── registry.py             (105) ScriptRegistry: index.json, manifest.json, versions, approve/withdraw
│   │   ├── evidence.py             (78)  per-step evidence from the AI execution
│   │   ├── values.py               (78)  TestDataRefs: plan values -> TEST_DATA env references
│   │   └── common.py               (24)  StepCode and helpers
│   ├── execution/
│   │   ├── runner.py               (270) ScriptRunner: preflight, run_case, run_plan, report
│   │   ├── catalog.py              (136) ScriptCatalog: approval/hash/fingerprint/test-data gate; AST reading
│   │   ├── process.py              (70)  pytest command, timeout, kill process tree
│   │   └── results.py              (158) classify result, build step results, actual result text
│   ├── analysis/failure_analyzer.py (269) evidence collection, rule signals, LLM classification
│   ├── recovery/ai_recovery.py     (435) RecoveryEngine: attempts, investigation, correction, validation
│   └── reporting/
│       ├── reporter.py             (150) JSON report paths + terminal printing
│       └── excel.py                (251) write_excel (regression) / write_script_excel (run-scripts)
├── tests/                                pytest suite (64 tests), see 09-run-build-test.md
│   ├── scripted_model.py           (163) Pydantic AI FunctionModel standing in for the LLM
│   ├── test_*.py                         9 test modules
│   ├── demo_app/                         local demo web app (login, profile, help) + demo_plan.json + server.py
│   └── fixtures/deepai_text_plan.txt     copy of the DeepAI text plan for parser tests
├── test_plans/                           input plans (ZTR_TEST_PLANS_DIR)
│   ├── sample_login_plan.json            example JSON plan (example.com; not runnable as is)
│   └── DeepAI.txt                        real Zero Touch text plan (5 chatbot-evaluation test cases)
│
│   ---- generated / environment (ignored by docs; do not edit by hand) ----
├── .venv/                                Python 3.11.9 virtual environment
├── output/                               ALL runtime output (git-ignored), see 04-data-layer.md
│   ├── runs/ generated_scripts/ script_runs/ recovery/ reports/ pipeline/ history/
│   └── manual_check/                     scratch folder from a manual check; safe to delete
├── output_demo_check/                    output of an earlier demo check (NOT git-ignored); safe to delete
├── __pycache__/, .pytest_cache/          Python caches
```

### Entry points

| Entry point | Purpose |
|---|---|
| `python main.py <command> ...` | The CLI. A first argument that is not a command means `run` (`python main.py --plan X` == `python main.py run --plan X`). |
| `python -m pytest` | Test suite. |
| `python -m tests.demo_app.server [--port 8765]` | Local demo web app for self-tests. |
| `python output/generated_scripts/<plan>/<case>/test_<case>_v00N.py [--headed] [--browser ...] [--result FILE] [--artifacts DIR]` | A generated script can also run on its own (exit 0 = passed). |
| `python docs/build_source_appendix.py` | Regenerates the source appendix of these docs. |
