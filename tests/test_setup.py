"""Precondition setup and plan URL reading for chained Zero Touch cases."""

from pathlib import Path

from regression_engine.config import Settings
from regression_engine.test_plan import TestPlanReader, build_agent_task, case_fingerprint
from regression_engine.test_plan.setup import setup_cases
from regression_engine.test_plan.text_plan import parse_text_plan

ROOT = Path(__file__).resolve().parents[1]


def reader(tmp_path):
    return TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={})


def test_amazon_later_cases_replay_earlier_plan_steps(tmp_path):
    plan = reader(tmp_path).read(ROOT / "test_plans" / "Amazon_Gaming_Laptop.txt")
    by_id = {case.id: case for case in plan.test_cases}
    assert setup_cases(plan, by_id["S1-TC1"]) == []
    assert [case.id for case in setup_cases(plan, by_id["S1-TC2"])] == ["S1-TC1"]
    assert [case.id for case in setup_cases(plan, by_id["S1-TC3"])] == ["S1-TC1", "S1-TC2"]
    assert by_id["S1-TC3"].steps[0].metadata.get("on_failure")
    assert [case.id for case in setup_cases(plan, by_id["S1-TC7"])] == [
        "S1-TC1", "S1-TC2", "S1-TC3", "S1-TC4", "S1-TC5", "S1-TC6",
    ]
    task = build_agent_task(plan, by_id["S1-TC2"])
    assert task.setup_steps[0].step_id == "SETUP-S1-TC1-S1"
    assert [step.step_id for step in task.steps] == ["S3", "S4"]


def test_deepai_cases_stay_independent(tmp_path):
    plan = reader(tmp_path).read(ROOT / "test_plans" / "DeepAI.txt")
    assert all(setup_cases(plan, case) == [] for case in plan.test_cases)
    later = reader(tmp_path).read(ROOT / "test_plans" / "R-DeepAI-01.txt")
    assert all(setup_cases(later, case) == [] for case in later.test_cases)
    before = case_fingerprint(plan, plan.get_test_case("S1-TC2"))
    assert len(before) == 16


def test_selecting_one_later_case_keeps_its_setup_and_fingerprint(tmp_path):
    from regression_engine.test_plan import select_test_cases

    plan = reader(tmp_path).read(ROOT / "test_plans" / "LeadInitiation.txt")
    full = case_fingerprint(plan, plan.get_test_case("S1-TC2"))
    selected = select_test_cases([plan], case_ids=["S1-TC2"])[0]
    case = selected.get_test_case("S1-TC2")

    assert [item.id for item in selected.test_cases] == ["S1-TC2"]
    assert [item.id for item in setup_cases(selected, case)] == ["S1-TC1"]
    assert case_fingerprint(selected, case) == full


def test_lead_later_scenario_rebuilds_the_required_record(tmp_path):
    plan = reader(tmp_path).read(ROOT / "test_plans" / "LeadInitiation.txt")
    by_id = {case.id: case for case in plan.test_cases}
    assert [case.id for case in setup_cases(plan, by_id["S1-TC2"])] == ["S1-TC1"]
    assert [case.id for case in setup_cases(plan, by_id["S2-TC1"])] == ["S1-TC1", "S1-TC2"]
    assert [case.id for case in setup_cases(plan, by_id["S3-TC1"])] == ["S1-TC1", "S1-TC2", "S1-TC3"]
    assert [case.id for case in setup_cases(plan, by_id["S4-TC1"])] == [
        "S1-TC1", "S1-TC2", "S1-TC3", "S1-TC4", "S1-TC5",
    ]
    assert [case.id for case in setup_cases(plan, by_id["S6-TC1"])] == [
        "S1-TC1", "S1-TC2", "S1-TC3", "S1-TC4",
    ]


def test_bold_base_url_is_read():
    raw, _ = parse_text_plan(
        "# Gemini\n\n**BASE_URL:** https://gemini.google.com/\n\n"
        "### TEST CASE S1-TC1: One\n\n**STEP 1: Open**\n\n**Steps:**\n1. Open the page.\n",
        "gemini",
    )
    assert raw["base_url"] == "https://gemini.google.com/"
