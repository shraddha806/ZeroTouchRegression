# 14. Security Review

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## Threat model in one paragraph

The engine runs locally with the user's privileges. It:

- reads test plans;
- drives a real browser against an application (possibly an internal one with real accounts);
- sends **screenshots and page content of that application to a third-party LLM provider**;
- lets that LLM **generate Python code that is executed on the local machine** (browser-use code cells);
- stores artifacts unencrypted on disk.

There is no network listener (apart from the test-only demo server on 127.0.0.1) and no multi-user access.

## What is already done well

| Control | Implementation |
|---|---|
| Secrets out of plans | `${VAR}` references and `ZTR_TESTDATA_<KEY>` overrides. The validator warns on plain-text secrets and errors on unset variables. |
| Secrets typed without exposure | The agent sees `<secret:key>` and uses `type_secret('key')`; values go to browser-use `sensitive_data`. The rules forbid reading back or printing secrets. |
| Masked models | `TestDataValue.value: SecretStr`; sensitive values serialize as `****`. |
| Redaction everywhere | `Redactor` on `execution.json`, `locators.json`, logs, `result.json`, `junit.xml`, `error.log`, recovery evidence and reasons. |
| No field values captured | `recorder.js` and the scripts' DOM capture never read input values (only `value_present`). ARIA snapshots are stripped of field values. Sensitive URL query parameters are redacted (`dom/sanitize.py`). |
| No secrets in scripts | `TEST_DATA` has `None` for sensitive keys, read from the environment at runtime. Generation is rejected if any secret value appears in the source. Locator candidates containing secrets are dropped. |
| Tamper resistance | Scripts are executed only if their file hash matches the manifest and the plan fingerprint matches. They are read through `ast`, never imported by the engine. Versions are append-only. |
| Process isolation | Each script runs in its own pytest process: plugin autoload off, private ini, `--confcutdir`, and kill of the process tree on timeout. |
| Navigation restriction | browser-use `allowed_domains` is limited to the application host plus `ZTR_ALLOWED_DOMAINS`; the rules say "do not open other websites". |
| Telemetry | `ANONYMIZED_TELEMETRY` defaults to `false` (`os.environ.setdefault` before importing browser-use). |
| Config output | `python main.py config` masks `*key*`/`*secret*` values. |
| `.env` ignored | `.gitignore` contains `.env` and `output/*`. |

## Findings and risks

| # | Severity | Finding | Recommendation |
|---|---|---|---|
| S1 | **High** | A real `BROWSER_USE_API_KEY` exists in `.env`, and it was **pasted into a chat conversation** during development. | **Rotate the key now** in the Browser Use dashboard. Treat any key shared in chat, tickets or screenshots as compromised. |
| S2 | **High** | The project is **not its own git repository**: `git rev-parse --show-toplevel` returns `C:/Users/shrad`, so the whole home folder is a repository. Nested `.gitignore` files apply, but one `git add -A` at the home level could commit unrelated personal files, and the history of this project is mixed with everything else. | `git init` inside the project folder (or move it). Check `git check-ignore .env` before the first commit. Review what the home-folder repo has already tracked. |
| S3 | **High** | **LLM-generated code runs on the host.** browser-use 1.x agents execute Python cells written by the model (`click`, `js`, `cdp`, arbitrary Python). A prompt injection in the application under test (or a malicious page) could make the model run harmful code with the user's privileges. | Run AI stages in a **disposable VM or container** with no access to personal files or credentials. Restrict `ZTR_ALLOWED_DOMAINS`. Prefer `run-scripts` (no LLM) for routine runs. |
| S4 | Medium | **Data sent to a third party:** screenshots, DOM/ARIA text and page content of the application under test go to the LLM provider (default: the Browser Use gateway). This may include personal or confidential data visible on screen. | Get data-protection approval. For internal apps, use a provider under contract (Azure OpenAI) or a local model (`ollama`). Use test accounts with synthetic data. |
| S5 | Medium | **Artifacts are unencrypted** and may show sensitive on-screen data (screenshots, traces, DOM snapshots, agent workspaces). Password fields are masked by browsers, but other personal data is not. | Restrict folder permissions. Prune `output/runs`, `script_runs` and `recovery` regularly. Do not upload full `output/` to shared CI artifacts; upload `reports/` only. |
| S6 | Medium | **The child pytest process inherits the full environment**, including LLM API keys, although scripts do not need them. | Pass an allow-list environment to `run_isolated` (keep `PATH`, `SYSTEMROOT`, `PLAYWRIGHT_BROWSERS_PATH`, the needed `ZTR_*` and the secret test data only). |
| S7 | Low | Redaction is plain substring replacement of known secret values (min length 3). Secrets that are transformed (URL-encoded, base64, partially shown) are not caught. | Accept, or add encoded variants to the `Redactor`. |
| S8 | Low | `sample_login_plan.json` stores `"password": "demo_password"` in plain text (the validator warns). The demo password is hard-coded in `tests/demo_app/site/login.html` and `tests/test_pipeline.py` (a test fixture, not a real secret). | Fine for fixtures. Never copy the pattern into real plans. |
| S9 | Low | `requirements.txt` has unpinned minimum versions: supply-chain drift. | Pin the versions and add a lockfile with hashes (`pip-compile --generate-hashes`). |
| S10 | Low | The script runtime runs whatever is in the approved `.py`. A tampered script with an updated manifest hash would run. | Protect `output/generated_scripts/` with version control and code review. Approvals record who approved. |
| S11 | Info | No authentication, authorization or input-validation surface exists beyond plan parsing (Pydantic). Plan files are trusted input from Zero Touch. | Validate the plan source if plans ever come from untrusted users. |

## Dependency vulnerabilities

No vulnerability scan has been run: UNKNOWN / NEEDS CONFIRMATION. Run:

```powershell
pip install pip-audit
pip-audit
```

## Secret-handling rules for contributors

1. Never put real secrets in plans, code, docs, tests or commit messages. Use `${VAR}` or `ZTR_TESTDATA_<KEY>`.
2. Never print `.env`. Use `python main.py config` (masked).
3. Never add a code path that reads `input.value` in the page (`recorder.js`, `DOM_SCRIPT`).
4. Any new artifact writer must go through `Redactor`.
5. Rotate any key that leaves the machine.
