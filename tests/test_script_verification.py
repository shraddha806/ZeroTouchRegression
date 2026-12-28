"""Generated scripts pause for a Salesforce verification code."""

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from regression_engine.codegen.render import RUNTIME

VERIFY_PAGE = """<!doctype html>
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

BLOCKED_PAGE = """<!doctype html>
<html>
  <head><title>Problem Verifying Your Identity | Salesforce</title></head>
  <body>
    <h2>Problem Verifying Your Identity</h2>
    <p>We can't send you a verification code right now. Please try again later.</p>
  </body>
</html>
"""


def runtime():
    namespace = {}
    exec(
        "import os, re, sys, time\n"
        "from contextlib import contextmanager\n"
        "from datetime import datetime\n"
        "from urllib.parse import urljoin\n"
        "from playwright.sync_api import Error as PlaywrightError\n" + RUNTIME,
        namespace,
    )
    return namespace


def open_page(html: str, path: Path):
    path.write_text(html, encoding="utf-8")
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto(path.as_uri())
    return playwright, browser, page


@pytest.mark.browser
def test_generated_runtime_waits_for_the_verification_code(tmp_path, monkeypatch):
    helpers = runtime()
    asked = []

    def read_code(attempt):
        asked.append(attempt)
        return "654321"

    monkeypatch.setitem(helpers, "read_verification_code", read_code)
    playwright, browser, page = open_page(VERIFY_PAGE, tmp_path / "verify.html")
    try:
        helpers["complete_verification"](page)
        assert asked == [1]
        assert page.title() == "Home | Salesforce"
        assert "Lightning" in page.inner_text("body")
    finally:
        browser.close()
        playwright.stop()


@pytest.mark.browser
def test_generated_runtime_does_not_pause_on_an_ordinary_page(tmp_path):
    helpers = runtime()
    playwright, browser, page = open_page(
        "<!doctype html><html><head><title>Profile settings</title></head><body><h1>Profile settings</h1></body></html>",
        tmp_path / "profile.html",
    )
    try:
        started = __import__("time").monotonic()
        helpers["complete_verification"](page)
        assert __import__("time").monotonic() - started < 3
    finally:
        browser.close()
        playwright.stop()


@pytest.mark.browser
def test_generated_runtime_reports_when_salesforce_cannot_send_a_code(tmp_path):
    helpers = runtime()
    playwright, browser, page = open_page(BLOCKED_PAGE, tmp_path / "blocked.html")
    try:
        with pytest.raises(AssertionError, match="could not send a verification code"):
            helpers["complete_verification"](page)
    finally:
        browser.close()
        playwright.stop()
