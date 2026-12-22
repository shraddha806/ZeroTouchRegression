# 12. Deployment Guide

[Back to the blueprint](../PROJECT_BLUEPRINT.md)

## Current state

**Nothing is deployed.** The engine runs on a developer workstation (Windows, PowerShell) by hand. There is no
Dockerfile, CI pipeline, scheduler configuration or hosting. Whether a target environment has been chosen is
UNKNOWN / NEEDS CONFIRMATION.

Because it is a CLI batch tool, "deployment" means installing it on a machine that:

1. has network access to the application under test;
2. for AI stages only, has access to the LLM provider;
3. can run headless Chromium;
4. keeps `output/generated_scripts/` between runs (the scripts and approvals are the asset).

## Recommended operating model

| Phase | Where | Command | LLM |
|---|---|---|---|
| Script creation (once per test case, and after plan changes) | QA workstation, headed | `python main.py --plan <plan> --headed` | yes |
| Review and approval | QA workstation | `python main.py approve <plan> --case <id> --by <name>` | no |
| Scheduled regression | CI runner / VM / container | `python main.py run-scripts <plan>` | no |
| Failure triage (optional) | workstation or CI | `python main.py recover <plan>` | yes |

Commit `output/generated_scripts/` to version control, or store it as a persistent volume, so CI runs the
approved versions. Today `output/*` is git-ignored. Decide on purpose whether to un-ignore `generated_scripts`
(UNKNOWN / NEEDS CONFIRMATION).

## Option 1: Windows machine with Task Scheduler (closest to today's setup)

```powershell
# one-time
cd C:\work\Zero_Touch_Regression
python -m venv .venv; .venv\Scripts\pip install browser-use==1.0.12 playwright==1.65.3 openpyxl==3.1.5 python-dotenv==1.2.4 pydantic==2.14.3 pydantic-settings==2.16.4 pytest==9.2.0
.venv\Scripts\python -m playwright install chromium
Copy-Item .env.example .env     # ZTR_HEADLESS=true; no LLM key needed for run-scripts

# schedule a nightly run at 02:00
schtasks /Create /TN "ZTR nightly" /SC DAILY /ST 02:00 /TR "cmd /c cd /d C:\work\Zero_Touch_Regression && .venv\Scripts\python main.py run-scripts DeepAI >> output\nightly.log 2>&1"
```

## Option 2: Docker (example; not in the repository)

```dockerfile
# Example only. The exact Playwright image tag that matches playwright==1.65.3 is UNKNOWN / NEEDS CONFIRMATION;
# a plain python image plus "playwright install --with-deps" avoids the question.
FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir browser-use==1.0.12 playwright==1.65.3 openpyxl==3.1.5 python-dotenv==1.2.4 \
        pydantic==2.14.3 pydantic-settings==2.16.4 pytest==9.2.0 \
 && python -m playwright install --with-deps chromium
COPY main.py pytest.ini ./
COPY regression_engine/ regression_engine/
COPY test_plans/ test_plans/
ENV ZTR_HEADLESS=true ANONYMIZED_TELEMETRY=false PYTHONUNBUFFERED=1
VOLUME ["/app/output"]
ENTRYPOINT ["python", "main.py"]
CMD ["run-scripts"]
```

```bash
docker build -t zero-touch-regression .
docker run --rm -v "$PWD/output:/app/output" zero-touch-regression run-scripts DeepAI
# AI stages: pass the key at runtime, never bake it into the image
docker run --rm -e BROWSER_USE_API_KEY -v "$PWD/output:/app/output" zero-touch-regression --plan DeepAI --case S1-TC1
```

Linux support is implemented (POSIX process-group kill) but **not tested**: UNKNOWN / NEEDS CONFIRMATION.

## Option 3: CI (GitHub Actions example; not in the repository)

```yaml
name: regression
on:
  schedule: [{ cron: "0 2 * * *" }]
  workflow_dispatch:
jobs:
  run-scripts:
    runs-on: windows-latest          # the tested platform
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11.9" }
      - run: pip install browser-use==1.0.12 playwright==1.65.3 openpyxl==3.1.5 python-dotenv==1.2.4 pydantic==2.14.3 pydantic-settings==2.16.4 pytest==9.2.0
      - run: python -m playwright install chromium
      - run: python main.py run-scripts DeepAI
        env:
          ZTR_HEADLESS: "true"
          # secrets used by the plans, e.g. APP_PASSWORD: ${{ secrets.APP_PASSWORD }}
      - uses: actions/upload-artifact@v4
        if: always()
        with: { name: regression-output, path: output/reports, retention-days: 30 }
```

The exit code gates the job: 0 means every case passed, 1 means a failure, BLOCKED or ERROR.

## Pre-deployment checklist

- [ ] The project has **its own git repository** (today it sits inside the home-folder repo `C:/Users/shrad`).
- [ ] `.env` is not committed; `git check-ignore .env` prints `.env`.
- [ ] Any provider key that was ever pasted into a chat, ticket or log has been **rotated**.
- [ ] Dependencies are installed with the pinned versions (browser-use **1.0.12**).
- [ ] `python -m playwright install chromium` succeeded on the target (`--with-deps` on Linux).
- [ ] `python -m pytest -q` shows 64 passed on the target, or at least the 23 pure tests.
- [ ] `python main.py validate <plan>` exits 0 for every scheduled plan.
- [ ] Every scheduled case has an **approved** script: `run-scripts` reports no `BLOCKED: awaiting approval`.
- [ ] The plan's sensitive test data is provided as environment variables or CI secrets (`ZTR_TESTDATA_*` or the
      `${VAR}` names). `run-scripts` reports BLOCKED if they are missing.
- [ ] The target can reach the application URL (the preflight is on by default).
- [ ] `ZTR_HEADLESS=true` and `ANONYMIZED_TELEMETRY=false` are set.
- [ ] `output/generated_scripts/` is persisted between runs; `output/reports/` is archived; old `runs/`,
      `script_runs/` and `recovery/` are pruned.
- [ ] CI does **not** set an LLM key unless AI recovery is intended (then use `run-scripts --recover`).

## Rollback

| What went wrong | Rollback |
|---|---|
| A new script version is bad | Withdraw it: set `"withdrawn": "<reason>"` on that version in `manifest.json`. The previous non-withdrawn version becomes current again (this mirrors `ScriptRegistry.withdraw`; there is no CLI command for it). Never edit the `.py` file, because the hash check blocks edited files. |
| An engine code change broke things | Restore the previous source copy or commit. Output formats are additive Pydantic models. |
| A plan change made scripts stale (BLOCKED: test case changed) | Restore the previous plan version, or re-run the AI execution to generate a new script. |
