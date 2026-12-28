"""Matching typed values from a passed execution to generated script inputs."""

from types import SimpleNamespace

from regression_engine.codegen.steps import (
    _stable_path,
    align_reported_inputs,
    collapse_reported_inputs,
    same_field,
    stabilize_locator_record_ids,
    stabilize_locator_timestamps,
)


def _action(target, value):
    return SimpleNamespace(target=target, value=value)


def test_engine_reentry_of_the_same_amount_is_one_reported_value():
    reported = collapse_reported_inputs([
        _action("Amount", "1000"),
        _action("Amount field", "1000"),
    ])
    assert [a.value for a in reported] == ["1000"]
    assert align_reported_inputs(["*Amount"], reported)[0].value == "1000"


def test_last_reported_value_wins_when_the_same_field_is_corrected():
    reported = collapse_reported_inputs([
        _action("Amount", "0"),
        _action("Amount", "1000"),
    ])
    assert reported[0].value == "1000"


def test_distinct_fields_stay_separate():
    assert not same_field("First Name", "Last Name")
    reported = collapse_reported_inputs([
        _action("First Name", "TestFirst"),
        _action("Last Name", "TestLead"),
    ])
    aligned = align_reported_inputs(["Last Name", "First Name"], reported)
    assert [a.value for a in aligned] == ["TestLead", "TestFirst"]


def test_quote_locator_uses_the_plan_timestamp_instead_of_the_ai_run_name():
    expression = stabilize_locator_timestamps(
        'page.locator("xpath=//a[normalize-space(.)=\'Quote_20261225235837\']")',
        ["Quote_{timestamp}"],
    )
    assert "Quote_20261225235837" not in expression
    assert "value('Quote_{timestamp}')" in expression
    compile(expression, "<locator>", "eval")


def test_opportunity_link_does_not_keep_the_ai_run_record_id():
    expression = stabilize_locator_record_ids(
        'page.locator("a[href=\\"/lightning/r/006fj00000SonVFAAZ/view\\"]")'
    )
    assert "006fj00000SonVFAAZ" not in expression
    assert '/lightning/r/006' in expression
    compile(expression, "<locator>", "eval")


def test_quote_record_ids_are_not_baked_into_url_checks():
    assert _stable_path("/lightning/r/Quote/0Q0fj0000048Lo9CAE/view") == "/lightning/r/Quote/[^/]+/view"
    assert _stable_path("/lightning/r/Lead/00Qfj0000181G7GEAU/view") == "/lightning/r/Lead/[^/]+/view"
    assert _stable_path("/lightning/r/00Qfj00001823xZEAQ/view") == "/lightning/r/Lead/[^/]+/view"
    assert _stable_path("/lightning/r/006fj00000Sp11xAAB/view") == "/lightning/r/Opportunity/[^/]+/view"


def test_salesforce_record_urls_accept_the_compact_live_path():
    from regression_engine.codegen.render import IMPORTS, RUNTIME

    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    pattern = namespace["path_pattern"]("/lightning/r/Lead/[^/]+/view")
    assert pattern.match("https://example.force.com/lightning/r/Lead/00Qfj00001823xZEAQ/view")
    assert pattern.match("https://example.force.com/lightning/r/00Qfj00001823xZEAQ/view")
    assert not pattern.match("https://example.force.com/lightning/o/Lead/list")
    opportunity = namespace["path_pattern"]("/lightning/r/Opportunity/[^/]+/view")
    assert opportunity.match("https://example.force.com/lightning/r/006fj00000Sp11xAAB/view")
