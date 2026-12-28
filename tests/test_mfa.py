"""Terminal verification-code handling for a login that stops on MFA."""

import asyncio
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from regression_engine.agent.mfa import complete_terminal_verification, looks_like_verification
from regression_engine.config import Settings
from regression_engine.agent.browser_session import ControlledBrowserSession

PAGE = """<!doctype html>
<html>
  <head><title>Verify Your Identity | Salesforce</title></head>
  <body>
    <h1>Verify Your Identity</h1>
    <p>Enter the verification code we texted to your phone.</p>
    <label>Verification Code <input aria-label="Verification Code"></label>
    <label><input type="checkbox"> Don't ask again</label>
    <button type="button" id="verify">Verify</button>
    <script>
      document.getElementById("verify").onclick = () => {
        const code = document.querySelector("input[aria-label='Verification Code']").value;
        if (code === "654321") {
          document.body.innerHTML = "<h1>Lightning</h1><p>Home</p>";
          document.title = "Home | Salesforce";
        } else {
          document.body.insertAdjacentHTML("beforeend", "<p>Invalid code</p>");
        }
      };
    </script>
  </body>
</html>
"""


def test_case_execution_receives_the_shared_login_profile(tmp_path):
    from regression_engine.agent.browser_agent import _CaseExecution
    from regression_engine.agent.recorder import ExecutionRecorder
    from regression_engine.models import TestCaseResult
    from regression_engine.test_plan.agent_task import AgentTask

    profile = tmp_path / "browser-profile"
    from datetime import datetime, timezone

    result = TestCaseResult(
        run_id="run",
        plan_id="Plan",
        test_case_id="S1-TC1",
        name="Case",
        started_at=datetime.now(timezone.utc),
    )
    from regression_engine.redaction import Redactor

    recorder = ExecutionRecorder(result, tmp_path / "case", Redactor({}))
    task = AgentTask(
        plan_id="Plan",
        suite_name="Suite",
        test_case_id="S1-TC1",
        test_case_name="Case",
        start_url="https://example.com/",
    )
    execution = _CaseExecution(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), None, task, recorder, profile_dir=profile)
    assert execution.profile_dir == profile


def test_verification_page_is_detected():
    assert looks_like_verification(
        "https://example.my.salesforce.com/_ui/identity/verification/method/SmsVerificationFinishUi/e",
        "Verify Your Identity | Salesforce",
        "Enter the verification code",
    )
    assert not looks_like_verification("https://example.my.salesforce.com/", "Home | Salesforce", "Leads")


@pytest.mark.browser
def test_terminal_code_is_entered_and_not_stored(tmp_path):
    async def run():
        settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)
        page_file = Path(tmp_path) / "verify.html"
        page_file.write_text(PAGE, encoding="utf-8")
        async with ControlledBrowserSession(settings) as session:
            page = await session.first_page()
            await page.goto(page_file.as_uri())
            result = await complete_terminal_verification(page, session, read_code=lambda attempt: "654321")
            title = await page.title()
            body = await page.inner_text("body")
            return result, title, body

    result, title, body = asyncio.run(run())
    assert result.completed
    assert title == "Home | Salesforce"
    assert "Lightning" in body
    assert "654321" not in body
