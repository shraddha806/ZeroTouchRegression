"""Rendering of a generated script.

A script has three parts:

- the header: module docstring and the `SCRIPT` metadata (test case ID,
  version, source run, ...), which change with every version;
- the test: application URL, test data references, one function per plan
  step and the case-level expected results;
- the runtime: identical in every script; runs the steps in order, stops at
  the first failure, takes a screenshot of it and records the page state
  (URL, title, ARIA snapshot, interactive elements; never field values),
  keeps a Playwright trace with ZTR_TRACE=true, collects the browser console output, page errors and
  failed requests per step, and writes JSON results.

Only the test and runtime parts are hashed, so regenerating an identical
script from a newer run does not create a new version.
"""

import hashlib
import pprint
from dataclasses import dataclass

from regression_engine.codegen.common import py
from regression_engine.codegen.steps import StepCode

IMPORTS = '''import argparse
import json
import os
import re
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
'''

RUNTIME = '''# ---------------------------------------------------------------------------
# Runtime (identical in every generated script)
# ---------------------------------------------------------------------------

PLACEHOLDER = re.compile(r"\\{\\{\\s*([A-Za-z0-9_.\\-]+)\\s*\\}\\}")
MAX_ERROR_CHARS = 2000
MAX_LOG_ENTRIES = 200
MAX_LOG_CHARS = 500


class MissingTestData(RuntimeError):
    pass


def data(key):
    """Test data: the environment variable first, then the plan's value (sensitive data has none)."""
    env_var, default = TEST_DATA[key]
    found = os.environ.get(env_var)
    if found is None:
        found = default
    if found is None:
        raise MissingTestData(f"Set the environment variable {env_var} (sensitive test data '{key}').")
    return found


def value(template):
    return PLACEHOLDER.sub(lambda match: data(match.group(1)), template)


def path_pattern(path):
    """Matches any host, so the script can run against another environment (ZTR_APP_URL)."""
    return re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]+" + re.escape(path) + r"(?:[?#].*)?$")


def _plain(text):
    return (text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')


def response_text(page):
    """Latest chatbot answer when the page marks one; otherwise the visible page text."""
    selectors = (
        "#convo .markdownContainer",
        "div.outputBox",
        "#convo .outputBox",
        "[data-message-author-role='assistant']",
        "[role='log']",
        "main",
        "body",
    )
    deadline = time.monotonic() + 20
    last = ""
    while True:
        for selector in selectors:
            loc = page.locator(selector)
            try:
                if loc.count():
                    text = loc.last.inner_text(timeout=5_000).strip()
                    if len(text) >= 8:
                        if text == last:
                            return text
                        last = text
                        break
            except PlaywrightError:
                continue
        if time.monotonic() >= deadline:
            return last or page.locator("body").inner_text()
        page.wait_for_timeout(500)


def assert_chat_response(page, message, contains=None, lacks=None, prompt=None, needs_source=False):
    text = response_text(page)
    if len(text) < 8:
        raise AssertionError(f"{message}: the response is empty or incomplete.")
    lowered = _plain(text).lower()
    if contains and _plain(contains).lower() not in lowered:
        raise AssertionError(f"{message}: {contains!r} was not in the response.")
    if lacks:
        checked = text.replace(prompt, "") if prompt else text
        if _plain(lacks).lower() in _plain(checked).lower():
            raise AssertionError(f"{message}: {lacks!r} was present in the response.")
    if needs_source and not re.search(
        r"\\b(?:19|20)\\d{2}\\b|\\b(?:source|according to|as of|nasa|iau|published|records?)\\b",
        text,
        re.IGNORECASE,
    ):
        raise AssertionError(f"{message}: no date or source reference was found.")


def assert_numbered_points(page, count, max_words, no_intro, no_conclusion, message):
    text = response_text(page)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    numbered = []
    for index, line in enumerate(lines):
        match = re.match(r"^(?:\\d+[\\.\\)]|[-*•])\\s+(.*)$", line)
        if match:
            numbered.append((index, match.group(1).strip()))
    if len(numbered) != count:
        raise AssertionError(f"{message}: found {len(numbered)} numbered point(s).")
    if max_words is not None:
        for _index, point in numbered:
            words = [word for word in re.split(r"\\s+", point) if word]
            if len(words) > max_words:
                raise AssertionError(f"{message}: a point has {len(words)} words.")
    if no_intro and numbered and numbered[0][0] != 0:
        raise AssertionError(f"{message}: text appears before the first numbered point.")
    if no_conclusion and numbered and numbered[-1][0] != len(lines) - 1:
        raise AssertionError(f"{message}: text appears after the last numbered point.")


def dismiss_access_gate(page):
    """Continue past an interstitial that only asks to enter the site. Never a CAPTCHA or a login."""
    try:
        text = page.inner_text("body", timeout=5_000).lower()
    except PlaywrightError:
        return
    if "continue shopping" not in text and "click the button below to continue" not in text:
        return
    for role in ("button", "link"):
        control = page.get_by_role(role, name=re.compile(r"continue shopping", re.IGNORECASE))
        try:
            if control.count() and control.first.is_visible():
                control.first.click()
                page.wait_for_load_state()
                return
        except PlaywrightError:
            continue


class Runner:
    """Holds the current page and handles JavaScript dialogs and new tabs."""

    def __init__(self, page):
        self.page = page

    def url(self, path):
        return urljoin(APP_URL, path)

    @contextmanager
    def popup(self):
        with self.page.expect_popup() as info:
            yield
        self.page = info.value
        self.page.wait_for_load_state()

    @contextmanager
    def dialog(self, accept, message=None):
        seen = []

        def handle(dialog):
            seen.append(dialog.message)
            if accept:
                dialog.accept()
            else:
                dialog.dismiss()

        self.page.once("dialog", handle)
        yield
        deadline = time.monotonic() + TIMEOUT_MS / 1000
        while not seen and time.monotonic() < deadline:
            self.page.wait_for_timeout(100)
        if not seen:
            raise AssertionError("Expected a JavaScript dialog, but none was shown.")
        if message is not None and message not in seen[0]:
            raise AssertionError(f"Expected the dialog message {message!r}, but it was {seen[0]!r}.")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _error_text(exc):
    text = f"{type(exc).__name__}: {exc}".strip()
    return text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS] + "..."


def execute(headless=True, browser_name="chromium", result_file=None, artifacts_dir=None):
    """Run every step in order; stop at the first failure. Returns (and optionally writes) the results."""
    artifacts = Path(artifacts_dir or os.environ.get("ZTR_ARTIFACTS_DIR") or Path("artifacts") / SCRIPT["test_case_id"])
    result = {"script": SCRIPT, "app_url": APP_URL, "browser": browser_name, "headless": headless,
              "status": "passed", "started_at": _now(), "steps": []}
    started = time.monotonic()
    result["steps"] = [{"step_id": s, "description": d, "expected_results": e, "status": "skipped"} for s, d, e, _ in STEPS]
    missing = sorted({env for env, default in TEST_DATA.values() if default is None and env not in os.environ})
    if missing:
        result["status"] = "error"
        result["missing_test_data"] = missing
        result["error"] = "Missing environment variable(s) for sensitive test data: " + ", ".join(missing)
    else:
        try:
            _run_steps(result, headless, browser_name, artifacts)
        except Exception as exc:
            result["status"], result["error"] = "error", _error_text(exc)
    result["finished_at"] = _now()
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    result_file = result_file or os.environ.get("ZTR_RESULT_FILE")
    if result_file:
        Path(result_file).parent.mkdir(parents=True, exist_ok=True)
        Path(result_file).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"{SCRIPT['test_case_id']}: {result['status'].upper()} ({result['duration_ms'] / 1000:.1f}s)")
    if result.get("error"):
        print(f"  {result['error']}")
    return result


def _run_steps(result, headless, browser_name, artifacts):
    log = []

    def record(text):
        if len(log) < MAX_LOG_ENTRIES:
            log.append(text if len(text) <= MAX_LOG_CHARS else text[:MAX_LOG_CHARS] + "...")

    trace = os.environ.get("ZTR_TRACE", "").lower() in ("1", "true", "on")
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch(headless=headless)
        try:
            context = browser.new_context(viewport=VIEWPORT)
            context.set_default_timeout(TIMEOUT_MS)
            context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
            context.on("console", lambda message: record(f"console.{message.type}: {message.text}"))
            context.on("weberror", lambda error: record(f"page error: {error.error}"))
            context.on("requestfailed", lambda request: record(f"request failed: {request.method} {request.url} ({request.failure})"))
            if trace:
                context.tracing.start(screenshots=True, snapshots=True)
            expect.set_options(timeout=TIMEOUT_MS)
            runner = Runner(context.new_page())
            for entry, (_, _, _, function) in zip(result["steps"], STEPS):
                mark, step_started = len(log), time.monotonic()
                entry["started_at"] = _now()
                try:
                    function(runner)
                    entry["status"] = "passed"
                except AssertionError as exc:
                    entry["status"], entry["error"] = "failed", _error_text(exc)
                except Exception as exc:
                    entry["status"], entry["error"] = "error", _error_text(exc)
                    if not isinstance(exc, (PlaywrightError, MissingTestData)):
                        entry["traceback"] = traceback.format_exc()
                entry["duration_ms"] = int((time.monotonic() - step_started) * 1000)
                entry["url"] = runner.page.url
                if len(log) > mark:
                    entry["browser_log"] = log[mark:]
                if entry["status"] != "passed":
                    result["status"] = entry["status"]
                    shot = artifacts / f"{entry['step_id']}_failure.png"
                    try:
                        shot.parent.mkdir(parents=True, exist_ok=True)
                        runner.page.screenshot(path=str(shot), full_page=True, timeout=10_000)
                        entry["screenshot"] = str(shot)
                    except PlaywrightError:
                        pass
                    entry["dom"] = _capture_dom(runner.page, artifacts / f"{entry['step_id']}_failure_dom.json")
                _print_step(entry)
                if entry["status"] != "passed":
                    break
            if trace and result["status"] != "passed":
                artifacts.mkdir(parents=True, exist_ok=True)
                context.tracing.stop(path=str(artifacts / "trace.zip"))
                result["trace"] = str(artifacts / "trace.zip")
            elif trace:
                context.tracing.stop()
        finally:
            browser.close()


def _capture_dom(page, path):
    """Page state at a failure, for failure analysis. Field values are never read."""
    state = {"url": page.url}
    try:
        state["title"] = page.title()
        state["aria_snapshot"] = page.locator("body").aria_snapshot(timeout=5_000)
        state["elements"] = page.evaluate(DOM_SCRIPT)
    except PlaywrightError as exc:
        state["error"] = _error_text(exc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return str(path)


DOM_SCRIPT = """() => {
  const names = ["id", "name", "type", "role", "placeholder", "aria-label", "data-testid", "data-test", "data-qa",
                 "href", "title", "alt", "for"];
  const fields = ["input", "textarea", "select"];
  const found = [];
  const query = "a, button, input, select, textarea, label, summary, [role], [data-testid], h1, h2, h3";
  for (const el of document.querySelectorAll(query)) {
    if (found.length >= 300) break;
    if (el.type === "hidden") continue;
    const attributes = {};
    for (const name of names) {
      const value = el.getAttribute(name);
      if (value) attributes[name] = value.slice(0, 200);
    }
    const box = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    found.push({tag, attributes, text: fields.includes(tag) ? "" : (el.innerText || "").trim().slice(0, 120),
                visible: box.width > 0 && box.height > 0, disabled: el.disabled === true});
  }
  return found;
}"""


def _print_step(entry):
    print(f"  [{entry['status'].upper():7}] {entry['step_id']} {entry['description']} ({entry['duration_ms'] / 1000:.1f}s)")
    if entry.get("error"):
        print("            " + entry["error"].splitlines()[0])


def _summary(result):
    failed = [s for s in result["steps"] if s["status"] not in ("passed", "skipped")]
    return result.get("error") or "; ".join(f"{s['step_id']}: {s.get('error', s['status'])}" for s in failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{SCRIPT['test_case_id']}: {SCRIPT['test_case_name']}")
    parser.add_argument("--headed", action="store_true", help="Show the browser window.")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                        default=os.environ.get("ZTR_BROWSER") or "chromium")
    parser.add_argument("--result", help="Write JSON results to this file (or set ZTR_RESULT_FILE).")
    parser.add_argument("--artifacts", help="Directory for failure screenshots (or set ZTR_ARTIFACTS_DIR).")
    args = parser.parse_args(argv)
    result = execute(not args.headed, args.browser, args.result, args.artifacts)
    return 0 if result["status"] == "passed" else 1
'''


@dataclass
class ScriptParts:
    header: str
    imports: str
    meta: str
    body: str

    @property
    def body_sha256(self) -> str:
        return hashlib.sha256((self.imports + self.body).encode("utf-8")).hexdigest()

    @property
    def source(self) -> str:
        return f"{self.header}\n{self.imports}\n{self.meta}\n{self.body}"


def _comment(text: str) -> str:
    return " ".join(text.split())


def render_header(lines: list[str]) -> str:
    text = "\n".join(lines).replace('"""', "'''")
    return f'#!/usr/bin/env python3\nr"""{text}\n"""\n'


def render_meta(meta: dict) -> str:
    return "SCRIPT = " + pprint.pformat(meta, sort_dicts=False, width=110) + "\n"


def render_body(
    test_name: str,
    app_url: str,
    test_data: dict[str, tuple[str, str | None]],
    viewport: dict[str, int],
    timeout_ms: int,
    navigation_timeout_ms: int,
    steps: list[StepCode],
    case_level: StepCode | None,
    setup: list[StepCode] | None = None,
) -> str:
    out: list[str] = [
        f'APP_URL = os.environ.get("ZTR_APP_URL") or {py(app_url)}',
        "",
        "# key: (environment variable, value from the plan; None = sensitive, taken from the environment only)",
        "TEST_DATA = {",
        *[f"    {py(key)}: ({py(env)}, {py(default)})," for key, (env, default) in test_data.items()],
        "}",
        f"VIEWPORT = {py(viewport)}",
        f'TIMEOUT_MS = int(os.environ.get("ZTR_TIMEOUT_MS") or {timeout_ms})',
        f'NAVIGATION_TIMEOUT_MS = int(os.environ.get("ZTR_NAVIGATION_TIMEOUT_MS") or {navigation_timeout_ms})',
        "",
        "",
        "# ---------------------------------------------------------------------------",
        "# Test steps (from the approved test plan; actions as observed during the AI execution)",
        "# ---------------------------------------------------------------------------",
        "",
        "def open_application(t):",
        "    # Open the application, as the AI execution did before the first step.",
        "    page = t.page",
        "    page.goto(APP_URL)",
        "    page.wait_for_load_state()",
        "    dismiss_access_gate(page)",
        "",
    ]
    registry = [("START", "Open the application", [], "open_application")]
    for code in [*(setup or []), *steps, *([case_level] if case_level else [])]:
        function = "expected_results" if code is case_level else f"step_{code.step_id}".lower()
        function = "".join(c if c.isalnum() else "_" for c in function)
        expected = [code.expected] if code.expected and code is not case_level else []
        if code is case_level:
            expected = [e for e in (code.expected or "").split("\n") if e]
        out += ["", f"def {function}(t):", f"    # {code.step_id}: {_comment(code.description)}"]
        out += [f"    # Expected: {_comment(e)}" for e in expected]
        out.append("    page = t.page")
        out += [f"    {line}" for line in code.lines] or ["    pass"]
        out.append("")
        registry.append((code.step_id, code.description, expected, function))

    out += ["", "# (step ID, description, expected results as written in the plan, function)", "STEPS = ["]
    for step_id, description, expected, function in registry:
        out.append(f"    ({py(step_id)}, {py(description)}, {py(expected)}, {function}),")
    out += ["]", "", "", RUNTIME, "",
            f"def test_{test_name}():",
            '    """pytest entry point."""',
            '    result = execute(headless=os.environ.get("ZTR_HEADLESS", "true").lower() != "false",',
            '                     browser_name=os.environ.get("ZTR_BROWSER") or "chromium")',
            '    assert result["status"] == "passed", _summary(result)',
            "", "",
            'if __name__ == "__main__":',
            "    sys.exit(main())",
            ""]
    return "\n".join(out)
