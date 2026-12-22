# 8. Frontend

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

**Not applicable.** The project has no frontend by explicit requirement ("No frontend; terminal only; JSON plans
in, JSON reports out"). There are no pages, components, state management, routing or styling.

The user-facing surfaces are:

| Surface | Produced by | Example |
|---|---|---|
| Terminal: live per-step lines | `main.print_step_update` | `[PASSED ] S2 (12.4s)` then `actual: ...` |
| Terminal: stage lines | `RegressionPipeline.say` / `_stage` | `  playwright_execution     COMPLETED passed: every step and assertion` |
| Terminal: final summary | `Reporter.print_regression`, `print_summary`, `print_case`, `print_recovery` | `Summary: 5 test case(s) in 1 plan(s): 1 PASSED, 4 FAILED` |
| Excel workbooks | `reporting/excel.py` | `output/reports/regression_<run>.xlsx` (sheets Summary / Results / Run) |
| JSON reports | `reporting/reporter.py` | `output/reports/*.json` |
| Screenshots and traces | AI agent; generated scripts | `python -m playwright show-trace output/script_runs/<run>/<plan>/<case>/trace.zip` |

The Zero Touch web application has its own frontend. This project must not access or change it.
