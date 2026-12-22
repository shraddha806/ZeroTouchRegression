# 15. Improvement Roadmap

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

Effort: S = under a day, M = days, L = a week or more. Items are ordered by priority within each group.

## Quick wins

| # | Improvement | Why | Effort |
|---|---|---|---|
| Q1 | Rotate the Browser Use API key; give the project its own git repository | Security findings S1/S2 | S |
| Q2 | Pin `requirements.txt` (`browser-use==1.0.12`, ...) and add a lockfile | Reproducible installs; 0.x is incompatible | S |
| Q3 | Add `output_demo_check/` to `.gitignore` (or delete the folder) | Avoid committing artifacts | S |
| Q4 | Mark every Chromium-launching test module with `pytest.mark.browser` | A real fast filter: `-m "not browser"` | S |
| Q5 | A `withdraw` CLI command (`python main.py withdraw --case X --version N --reason ...`) | Rollback without editing JSON | S |
| Q6 | A `clean` CLI command with retention (`--keep-days 14`) for `runs/`, `script_runs/` and `recovery/` | Unbounded disk growth | S |
| Q7 | Allow-list the environment passed to the script process | Security finding S6 | S |
| Q8 | Ruff configuration, plus a pre-commit hook | Consistency | S |

## Medium term

| # | Improvement | Why | Effort |
|---|---|---|---|
| M1 | Decide on the DeepAI TC2-TC5 timestamp validations: a plan wording change in Zero Touch, or an engine rule that treats "record the time" as a measured value (the step duration is already captured) | Unblocks script generation for 4 cases | S-M |
| M2 | Dynamic-content assertion mode for chatbots: semantic checks at run time with a cheap LLM, opt-in, kept separate from the deterministic scripts | Fact assertions are brittle on varying answers | M |
| M3 | Replace the private `_daemon_request` call with a public browser-use API; add a browser-use version guard at startup | Upgrade safety | M |
| M4 | Make `run` default to no recovery, matching `run-scripts`, or prompt before LLM use | Cost predictability | S |
| M5 | Preflight: treat 5xx responses as unreachable (configurable) | Clearer BLOCKED vs ERROR | S |
| M6 | iframe support in generation (`frame_locator`) and `prompt()` dialogs | Fewer REJECTED generations | M |
| M7 | Official CI pipeline (Windows runner) and a Dockerfile, tested on Linux | Scheduled regressions | M |
| M8 | A JUnit XML aggregate for the whole `run-scripts` run | Native CI test reporting | S |
| M9 | Coverage measurement (`pytest-cov`) and a coverage gate | Quality visibility | S |

## Long term

| # | Improvement | Why | Effort |
|---|---|---|---|
| L1 | Parallel script execution (N pytest processes) | Wall-clock time of large suites | M |
| L2 | Run AI stages in a sandbox (container or VM) automatically | Security finding S3 | L |
| L3 | A trend dashboard from `history/executions.jsonl` (flaky detection, pass-rate over time). Must stay outside Zero Touch, and should be static HTML or Excel to respect "no frontend" | Insight | M |
| L4 | Multi-browser verification of approved scripts (chromium, firefox, webkit matrix) | Cross-browser regressions | M |
| L5 | A formal plan schema (JSON Schema) agreed with Zero Touch, versioned | Fewer alias heuristics; the text parser is fragile | M |
| L6 | Visual regression (screenshot diff) as an optional assertion source | Catches layout regressions | L |

## Technical debt

| Area | Debt |
|---|---|
| `codegen/steps.py`, `codegen/assertions.py` | Heuristic-heavy (regexes for facts, dates and role words). Needs more unit tests with real-world pages. |
| `locators/manager.py` | Substring matching of page actions (`open`, `wait`, ...) |
| `main.py` | Settings mutated after `lru_cache` (`settings.headless = False`). Fine for a CLI; awkward for embedding. |
| Exit codes | `EXIT_NOT_IMPLEMENTED` is unused; 2 overlaps with argparse errors |
| Text plan parser | Bound to the exact Zero Touch markdown layout |
