"""A scripted stand-in for the LLM, for testing the AI browser agent without an API key.

It is a Pydantic AI `FunctionModel`, so Browser Use runs its real agent loop:
the scripted model writes Python cells that drive the real browser through
Browser Use's helpers, reads the cell output, and delivers a `StepReport`
whose verdict depends on what the browser actually showed.
"""

import re
from dataclasses import dataclass, field

from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel


@dataclass
class StepScript:
    action: str
    target: str
    css: str
    code: str
    expect: str
    value: str | None = None


H1 = "js(\"document.querySelector('h1').textContent\")"

DEMO_SCRIPTS: dict[str, StepScript] = {
    "S2": StepScript("fill", "Username field", "#username", (
        "js(\"document.querySelector('#username').focus()\")\n"
        "type_text('alice')\n"
        "js(\"document.querySelector('#username').value\")"
    ), "alice", value="alice"),
    "S3": StepScript("fill", "Password field", "#password", (
        "js(\"document.querySelector('#password').focus()\")\n"
        "type_secret('password')\n"
        "'password entered: ' + str(js(\"document.querySelector('#password').value.length > 0\"))"
    ), "password entered: True", value="password"),
    "S4": StepScript("click", "Sign in button", "#sign-in", (
        "import time\n"
        "js(\"document.querySelector('#sign-in').click()\")\n"
        "time.sleep(1.5)\n"
        "wait_for_load()\n"
        "page_info()['url'] + ' | ' + " + H1 + " + ' | ' + str(js(\"(document.querySelector('#error')||{}).textContent||''\"))"
    ), "Profile settings"),
    "S5": StepScript("select", "Country dropdown", "#country", (
        "js(\"\"\"const s = document.querySelector('#country');\n"
        "const o = [...s.options].find(o => o.text === 'Germany');\n"
        "s.value = o.value;\n"
        "s.dispatchEvent(new Event('input', {bubbles: true}));\n"
        "s.dispatchEvent(new Event('change', {bubbles: true}));\n"
        "return 'selected: ' + s.options[s.selectedIndex].text\"\"\")"
    ), "selected: Germany", value="Germany"),
    "S6": StepScript("check", "Subscribe to newsletter checkbox", "#newsletter", (
        "r = js(\"const b = document.querySelector('#newsletter').getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]\")\n"
        "click_at_xy(r[0], r[1])\n"
        "'checked: ' + str(js(\"document.querySelector('#newsletter').checked\"))"
    ), "checked: True"),
    "S7": StepScript("choose_radio", "Pro radio button", "#plan-pro", (
        "js(\"document.querySelector('#plan-pro').click()\")\n"
        "js(\"return 'pro=' + document.querySelector('#plan-pro').checked + ' basic=' + document.querySelector('input[value=basic]').checked\")"
    ), "pro=true basic=false"),
    "S8": StepScript("click", "Save button", "#save", (
        "r = js(\"const b = document.querySelector('#save').getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]\")\n"
        "click_at_xy(r[0], r[1])\n"
        "js(\"return getComputedStyle(document.querySelector('#modal-backdrop')).display + ' | ' + document.querySelector('#modal-summary').textContent\")"
    ), "block | Country: Germany, newsletter: yes, plan: pro"),
    "S9": StepScript("click", "Confirm button in the dialog", "#confirm", (
        "js(\"document.querySelector('#confirm').click()\")\n"
        "js(\"return getComputedStyle(document.querySelector('#modal-backdrop')).display + ' | ' + document.querySelector('#status').textContent\")"
    ), "none | Profile saved"),
    "S10": StepScript("accept_dialog", "Delete account button", "#delete", (
        "import time\n"
        "js(\"setTimeout(() => document.querySelector('#delete').click(), 50)\")\n"
        "time.sleep(0.7)\n"
        "info = page_info()\n"
        "cdp('Page.handleJavaScriptDialog', accept=True)\n"
        "time.sleep(0.3)\n"
        "str(info) + ' | ' + js(\"document.querySelector('#status').textContent\")"
    ), "Account deleted"),
    "S11": StepScript("click", "Help link", "#help-link", (
        "import time\n"
        "js(\"document.querySelector('#help-link').click()\")\n"
        "time.sleep(1)\n"
        "wait_for_load()\n"
        "page_info()['url'] + ' | ' + " + H1
    ), "Help center"),
    "S12": StepScript("verify", "Help center heading", "h1", "js(\"document.body.innerText\")", "Help center"),
    "VERIFY": StepScript("verify", "Page heading", "h1", H1, "Help center"),
}


def _latest_task(messages: list) -> str:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str) and "finish with the step report" in part.content:
                    return part.content
    return ""


@dataclass
class ScriptedTester:
    scripts: dict[str, StepScript] = field(default_factory=lambda: dict(DEMO_SCRIPTS))
    never_finish: bool = False
    tasks_seen: list[str] = field(default_factory=list)
    analyses: list[dict] = field(default_factory=list)
    instructions_seen: list[str] = field(default_factory=list)

    def model(self) -> FunctionModel:
        return FunctionModel(self.respond)

    def respond(self, messages: list, info: AgentInfo) -> ModelResponse:
        system = [info.instructions or ""] + [str(getattr(p, "content", "")) for m in messages if isinstance(m, ModelRequest)
                                              for p in m.parts if type(p).__name__ in ("SystemPromptPart",)]
        brief = next((s for s in system if "Failure investigation" in s), None)
        if brief and brief not in self.instructions_seen:
            self.instructions_seen.append(brief)
        if not any(t.name == "python" for t in info.function_tools) and info.output_tools:
            return self._analyse(messages, info)
        task = _latest_task(messages)
        if task and (not self.tasks_seen or self.tasks_seen[-1] != task):
            self.tasks_seen.append(task)
        match = re.search(r"\[(S\d+)\] and nothing else", task)
        key = match.group(1) if match else "VERIFY"
        script = self.scripts[key]

        last = messages[-1]
        returns = [p for p in getattr(last, "parts", []) if isinstance(p, ToolReturnPart) and p.tool_name == "python"]
        if self.never_finish or not returns:
            if not self.never_finish and _is_nudge(last, task):
                return self._finish(script, "blocked", "no result", False, "Asked to deliver before acting.")
            return ModelResponse(parts=[ToolCallPart("python", {"code": script.code})])

        output = returns[-1].content
        output = output[0] if isinstance(output, list) else output
        passed = script.expect in str(output)
        return self._finish(script, "passed" if passed else "failed", str(output).strip(), passed,
                            None if passed else f"Expected '{script.expect}' but observed: {str(output).strip()}",
                            verify=key == "VERIFY")

    def _analyse(self, messages: list, info: AgentInfo) -> ModelResponse:
        """Failure analysis request (structured output): classify from what the evidence shows."""
        content = next(p.content for m in messages if isinstance(m, ModelRequest)
                       for p in m.parts if isinstance(p, UserPromptPart))
        parts = content if isinstance(content, list) else [content]
        text = "\n".join(p for p in parts if isinstance(p, str))
        if "Invalid username or password" in text:
            analysis = {"classification": "application_defect", "confidence": "high", "automation_issue": False,
                        "summary": "Sign-in was rejected: the page shows 'Invalid username or password'.",
                        "evidence": ["alert: Invalid username or password"], "affected_step_id": "S4"}
        elif "timed out waiting for an element" in text:
            analysis = {"classification": "locator_change", "confidence": "medium", "automation_issue": True,
                        "summary": "The Sign in button locator no longer matches any element.",
                        "evidence": ["the click timed out waiting for the button"],
                        "suggested_correction": "Locate the submit button of the sign-in form by its current name.",
                        "affected_step_id": "S4"}
        else:
            analysis = {"classification": "unknown", "confidence": "low", "automation_issue": False,
                        "summary": "Not enough evidence."}
        self.analyses.append({"prompt": text, "screenshot": any(not isinstance(p, str) for p in parts), **analysis})
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, analysis)])

    def _finish(self, script: StepScript, status: str, actual: str, met: bool, reason: str | None,
                verify: bool = False) -> ModelResponse:
        report = {
            "status": status,
            "actions_performed": [{"action": script.action, "target": script.target, "value": script.value,
                                   "outcome": actual[:200]}],
            "elements_used": [{"description": script.target, "css_selector": script.css}],
            "actual_result": actual,
            "expected_result_met": met,
            "checks": [{"expected": "The Help center page is displayed", "actual": actual, "met": met}] if verify else [],
            "failure_reason": reason,
        }
        return ModelResponse(parts=[ToolCallPart("finish", {"result": report, "success": met})])


def _is_nudge(last, task: str) -> bool:
    return any(
        isinstance(p, UserPromptPart) and isinstance(p.content, str) and p.content != task
        for p in getattr(last, "parts", [])
    )
