import json
from pathlib import Path

import pytest

from regression_engine.config import Settings
from regression_engine.models import ActionType, DataSource, Severity, TestCaseSelectionError
from regression_engine.test_plan import (
    TestPlanReader,
    TestPlanReadError,
    TestPlanValidator,
    build_agent_task,
    select_test_cases,
)


def make_reader(tmp_path: Path, env: dict[str, str] | None = None, base_url: str | None = None) -> TestPlanReader:
    settings = Settings(ZTR_TEST_PLANS_DIR=tmp_path, ZTR_BASE_URL=base_url)
    return TestPlanReader(settings, env=env or {})


def write_plan(tmp_path: Path, content, name: str = "plan.json") -> Path:
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


SNAKE_PLAN = {
    "plan_id": "TP-1",
    "name": "Login suite",
    "base_url": "https://app.test",
    "preconditions": ["App is deployed"],
    "test_data": {"username": "alice", "password": "${APP_PASSWORD}"},
    "test_cases": [
        {
            "id": "TC-1",
            "title": "Login works",
            "tags": ["smoke"],
            "preconditions": "User exists",
            "expected_result": "User lands on dashboard",
            "steps": [
                {"id": "S1", "action": "navigate", "description": "Open the login page", "value": "/login"},
                {"id": "S2", "action": "type", "description": "Enter the username", "target": "Username", "value": "{{username}}"},
                {"id": "S3", "action": "fill", "description": "Enter the password", "target": "Password", "value": "{{password}}"},
                {"id": "S4", "action": "click", "description": "Click the login button", "target": "Login",
                 "expected_result": "Dashboard is displayed"},
            ],
        },
        {
            "id": "TC-2",
            "title": "Logout works",
            "tags": ["regression"],
            "steps": [{"id": "S1", "description": "Click the logout link", "expected": "Login page is shown"}],
        },
    ],
}


def test_reads_suite_url_cases_steps_data_and_expectations(tmp_path):
    reader = make_reader(tmp_path, env={"APP_PASSWORD": "s3cret"})
    plan = reader.read(write_plan(tmp_path, SNAKE_PLAN))

    assert plan.suite.id == "TP-1" and plan.suite.name == "Login suite"
    assert plan.application_url == "https://app.test"
    assert plan.preconditions == ["App is deployed"]
    assert [(c.id, c.name) for c in plan.test_cases] == [("TC-1", "Login works"), ("TC-2", "Logout works")]

    case = plan.test_cases[0]
    assert case.preconditions == ["User exists"]
    assert case.expected_results == ["User lands on dashboard"]
    assert [s.action for s in case.steps] == [ActionType.NAVIGATE, ActionType.FILL, ActionType.FILL, ActionType.CLICK]
    assert case.steps[3].expected_result == "Dashboard is displayed"
    assert plan.test_cases[1].steps[0].expected_result == "Login page is shown"

    assert plan.test_data["username"].reveal() == "alice"
    password = plan.test_data["password"]
    assert password.reveal() == "s3cret"
    assert password.sensitive and password.source == DataSource.ENV_REFERENCE

    assert TestPlanValidator().validate(plan).is_valid


def test_camel_case_nested_suite_and_text_steps(tmp_path):
    raw = {
        "testSuite": {
            "suiteId": "SUITE-9",
            "suiteName": "Checkout",
            "environment": {"appURL": "https://shop.test"},
            "testCases": [
                {
                    "testCaseId": "TC-CHK-1",
                    "testCaseName": "Guest checkout",
                    "preConditions": "- Cart has one item\n- User is logged out",
                    "testSteps": ["1. Open the cart page", "2. Click the checkout button"],
                    "expectedResults": ["Order confirmation is shown"],
                    "testData": [{"name": "card_number", "value": "4111111111111111"}],
                    "customField": "kept",
                }
            ],
        }
    }
    plan = make_reader(tmp_path).read(write_plan(tmp_path, raw))

    assert plan.suite.id == "SUITE-9" and plan.suite.name == "Checkout"
    assert plan.application_url == "https://shop.test"
    case = plan.test_cases[0]
    assert case.id == "TC-CHK-1" and case.name == "Guest checkout"
    assert case.preconditions == ["Cart has one item", "User is logged out"]
    assert [(s.id, s.description) for s in case.steps] == [("S1", "Open the cart page"), ("S2", "Click the checkout button")]
    assert case.metadata == {"custom_field": "kept"}
    assert case.test_data["card_number"].sensitive

    result = TestPlanValidator().validate(plan)
    assert result.is_valid
    assert any("plain text" in i.message for i in result.warnings)


def test_env_override_supplies_value_without_editing_plan(tmp_path):
    raw = {**SNAKE_PLAN, "test_data": {"username": "alice", "password": None}}
    path = write_plan(tmp_path, raw)

    missing = TestPlanValidator().validate(make_reader(tmp_path).read(path))
    assert not missing.is_valid
    assert any("ZTR_TESTDATA_PASSWORD" in i.message for i in missing.errors)

    plan = make_reader(tmp_path, env={"ZTR_TESTDATA_PASSWORD": "from-env"}).read(path)
    assert plan.test_data["password"].reveal() == "from-env"
    assert plan.test_data["password"].source == DataSource.ENV_OVERRIDE
    assert TestPlanValidator().validate(plan).is_valid


def test_missing_env_reference_is_an_error(tmp_path):
    plan = make_reader(tmp_path).read(write_plan(tmp_path, SNAKE_PLAN))
    result = TestPlanValidator().validate(plan)
    assert any("APP_PASSWORD" in i.message for i in result.errors)


def test_env_reference_directly_in_step_value(tmp_path):
    raw = {
        "name": "Suite", "url": "https://app.test",
        "test_cases": [{"id": "TC-1", "name": "Token login", "steps": [
            {"action": "fill", "description": "Enter the API token", "target": "Token field", "value": "${API_TOKEN}"},
            {"action": "assert_visible", "description": "Welcome banner is visible", "target": "Banner"},
        ]}],
    }
    plan = make_reader(tmp_path, env={"API_TOKEN": "tok-123"}).read(write_plan(tmp_path, raw))
    assert plan.test_cases[0].steps[0].value == "{{API_TOKEN}}"

    task = build_agent_task(plan, plan.test_cases[0])
    assert "tok-123" not in task.prompt()
    assert "<secret:API_TOKEN>" in task.prompt()
    assert task.sensitive_data_for_agent() == {"API_TOKEN": "tok-123"}


def test_secrets_are_masked_in_serialized_plan(tmp_path):
    plan = make_reader(tmp_path, env={"APP_PASSWORD": "s3cret"}).read(write_plan(tmp_path, SNAKE_PLAN))
    dumped = json.dumps(plan.model_dump(mode="json"))
    assert "s3cret" not in dumped
    assert "alice" in dumped


def test_validator_reports_missing_and_ambiguous_information(tmp_path):
    raw = {
        "name": "Broken suite",
        "test_cases": [
            {"id": "TC-1", "name": "Dup A", "steps": [
                {"id": "S1", "action": "fill", "description": "Fill in the form fields etc", "target": "Form"},
                {"id": "S1", "description": "Click it"},
                {"id": "S3", "description": "Enter the user email address", "value": "{{email}}"},
            ]},
            {"id": "TC-1", "name": "", "steps": []},
        ],
    }
    result = TestPlanValidator().validate(make_reader(tmp_path).read(write_plan(tmp_path, raw)))
    messages = [(i.severity, i.message) for i in result.issues]

    def has(severity, fragment):
        return any(s == severity and fragment in m for s, m in messages)

    assert not result.is_valid
    assert has(Severity.ERROR, "No application URL")
    assert has(Severity.ERROR, "Duplicate test case ID 'TC-1'")
    assert has(Severity.ERROR, "Duplicate step ID 'S1'")
    assert has(Severity.ERROR, "'fill' step has no value")
    assert has(Severity.ERROR, "Placeholder '{{email}}' has no matching test data")
    assert has(Severity.ERROR, "Test case has no steps")
    assert has(Severity.WARNING, "vague wording ('etc')")
    assert has(Severity.WARNING, "too short to be unambiguous")
    assert has(Severity.WARNING, "No expected results")
    assert has(Severity.WARNING, "Test case has no name")


def test_base_url_falls_back_to_env_setting(tmp_path):
    raw = {"name": "S", "test_cases": [{"id": "TC-1", "name": "N", "steps": ["Open the home page and check the title"]}]}
    plan = make_reader(tmp_path, base_url="https://fallback.test").read(write_plan(tmp_path, raw))
    assert plan.application_url == "https://fallback.test"
    assert plan.application_url_source == "env"


def test_read_errors_are_clear(tmp_path):
    reader = make_reader(tmp_path)
    with pytest.raises(TestPlanReadError, match="Invalid JSON at line 1"):
        reader.read(write_plan(tmp_path, "{not json", "bad.json"))
    with pytest.raises(TestPlanReadError, match="empty"):
        reader.read(write_plan(tmp_path, "  ", "empty.json"))
    with pytest.raises(TestPlanReadError, match="not found"):
        reader.discover(Path("does_not_exist.json"))


def test_discovery_and_read_all_continue_past_bad_files(tmp_path):
    write_plan(tmp_path, SNAKE_PLAN, "a.json")
    write_plan(tmp_path, "{oops", "b.json")
    reader = make_reader(tmp_path)

    assert reader.discover(Path("a")) == [tmp_path / "a.json"]
    outcomes = reader.read_all()
    assert [o.path.name for o in outcomes] == ["a.json", "b.json"]
    assert outcomes[0].plan is not None and outcomes[1].error


def test_select_individual_cases_tags_and_full_suite(tmp_path):
    plan = make_reader(tmp_path).read(write_plan(tmp_path, SNAKE_PLAN))

    assert [c.id for c in select_test_cases([plan])[0].test_cases] == ["TC-1", "TC-2"]
    assert [c.id for c in select_test_cases([plan], case_ids=["tc-2"])[0].test_cases] == ["TC-2"]
    assert [c.id for c in select_test_cases([plan], tags=["smoke"])[0].test_cases] == ["TC-1"]
    with pytest.raises(TestCaseSelectionError, match="TC-404"):
        select_test_cases([plan], case_ids=["TC-404"])
    with pytest.raises(TestCaseSelectionError):
        select_test_cases([plan], tags=["nope"])
