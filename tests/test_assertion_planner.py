from datetime import datetime, timezone

from regression_engine.codegen.assertions import AssertionPlanner, Target
from regression_engine.models import DomSnapshot, ElementDescriptor


def snapshot(*elements, aria="") -> DomSnapshot:
    return DomSnapshot(label="x", captured_at=datetime.now(timezone.utc), aria_snapshot=aria,
                       interactive_elements=[ElementDescriptor(**e) for e in elements])


def codes(assertions):
    return [a.code for a in assertions]


def test_nothing_is_asserted_that_was_not_seen():
    after = snapshot({"tag": "h1", "role": "heading", "accessible_name": "Dashboard"})

    assert AssertionPlanner().for_expected("'Welcome back' is shown", after, None, None, []) == []
    assert AssertionPlanner().for_expected("The report is generated", after, None, None, []) == []


def test_quoted_text_prefers_the_element_that_showed_it():
    after = snapshot({"tag": "p", "role": "alert", "text": "Invalid username or password"},
                     aria='- alert: Invalid username or password')

    result = AssertionPlanner().for_expected("An error 'Invalid username or password' appears", after, None, None, [])

    assert codes(result) == [
        "expect(page.get_by_role('alert'), \"An error 'Invalid username or password' appears\")"
        ".to_contain_text('Invalid username or password')"
    ]


def test_longest_name_wins_and_state_is_observed_state():
    after = snapshot(
        {"tag": "a", "role": "link", "accessible_name": "Help"},
        {"tag": "h1", "role": "heading", "accessible_name": "Help center"},
        {"tag": "button", "role": "button", "accessible_name": "Submit", "enabled": False},
    )

    result = codes(AssertionPlanner().for_expected("Help center is shown and Submit is disabled", after, None, None, []))

    assert "expect(page.get_by_role('heading', name='Help center', exact=True), "\
           "'Help center is shown and Submit is disabled').to_be_visible()" in result
    assert any("name='Submit'" in c and c.endswith(".to_be_disabled()") for c in result)
    assert not any("name='Help'," in c for c in result)


def test_disappearance_and_role_words_use_the_step_elements():
    before = snapshot({"tag": "div", "role": "dialog", "accessible_name": "Edit user"})
    after = snapshot({"tag": "input", "type": "checkbox", "role": "checkbox", "accessible_name": "Active", "checked": False})
    target = Target("active_checkbox", ElementDescriptor(tag="input", type="checkbox", role="checkbox",
                                                         accessible_name="Active", checked=False))

    closed = codes(AssertionPlanner().for_expected("The modal closes", after, before, None, []))
    unchecked = codes(AssertionPlanner().for_expected("The checkbox is cleared", after, before, None, [target]))

    assert closed == ["expect(page.get_by_role('dialog', name='Edit user', exact=True), 'The modal closes').to_be_hidden()"]
    assert unchecked == ["expect(active_checkbox, 'The checkbox is cleared').not_to_be_checked()"]


CHAT_ARIA = """- complementary:
  - text: Today Apollo 11 First Moonwalk
- main:
  - textbox "Message AI Chat..."
  - paragraph:
    - text: Neil Armstrong was the first person to walk on the Moon. He stepped onto the lunar surface on
    - strong: July 21, 1969, at 02:56:15 UTC
    - text: ", during"
    - strong: Apollo 11
- contentinfo"""


def test_facts_shown_in_the_main_content_are_asserted_dates_in_any_format():
    after = snapshot(aria=CHAT_ARIA)
    planner = AssertionPlanner(typed=["Who was the first person to walk on the Moon?"])

    name = codes(planner.for_expected("AI response identifies Neil Armstrong as the first person to walk on the Moon",
                                      after, None, None, []))
    date = codes(planner.for_expected("AI response provides July 21, 1969 (UTC) as the date", after, None, None, []))

    assert name == ["expect(page.get_by_role(\"main\"), 'AI response identifies Neil Armstrong as the first person to "
                    "walk on the Moon').to_contain_text('Neil Armstrong', ignore_case=True, timeout=max(TIMEOUT_MS, 60_000))"]
    assert len(date) == 1 and 'page.get_by_role("main")' in date[0] and "re.compile(" in date[0]
    import re
    pattern = re.search(r"re\.compile\('(.+?)', re\.IGNORECASE\)", date[0]).group(1).replace("\\\\", "\\")
    assert re.search(pattern, "at 02:56 UTC on 21 July 1969, during", re.IGNORECASE)
    assert re.search(pattern, "on July 21st 1969", re.IGNORECASE)
    assert not re.search(pattern, "on July 20, 1969", re.IGNORECASE)


def test_facts_not_shown_or_typed_by_the_test_are_not_asserted():
    after = snapshot(aria=CHAT_ARIA)
    planner = AssertionPlanner(typed=["Tell me about Apollo 11"])

    assert planner.for_expected("Identifies Buzz Aldrin and 1972", after, None, None, []) == []
    assert planner.for_expected("Identifies Apollo 11 as the mission", after, None, None, []) == []


def test_title_with_alternatives():
    after = snapshot().model_copy(update={"title": "AI Chat"})

    result = codes(AssertionPlanner().for_expected('Page title contains "DeepAI" or "Chat"', after, None, None, []))

    assert result == ["expect(page, 'Page title contains \"DeepAI\" or \"Chat\"').to_have_title("
                      "re.compile('DeepAI|Chat', re.IGNORECASE))"]


def test_url_assertion_only_when_the_step_navigated_and_text_talks_about_a_page():
    after = snapshot()

    assert AssertionPlanner().for_expected("The orders page opens", after, None, None, []) == []
    result = codes(AssertionPlanner().for_expected("The orders page opens", after, None, "/orders", []))
    assert result == ["expect(page, 'The orders page opens').to_have_url(path_pattern('/orders'))"]


def test_sales_path_tab_is_not_treated_as_a_convert_option():
    after = snapshot(
        {"tag": "a", "role": "option", "accessible_name": "New", "classes": ["tabHeader"]},
        {"tag": "input", "role": "radio", "accessible_name": "Create New Account"},
        {"tag": "input", "role": "radio", "accessible_name": "Choose Existing Account"},
    )

    result = codes(AssertionPlanner().for_expected(
        "Account field displays options to create new or select existing", after, None, None, [],
    ))

    assert not any("name='New'" in code for code in result)


def test_search_initiation_expected_result_uses_results_url():
    after = snapshot()
    text = "User can initiate search for gaming laptops via homepage link or search bar."

    assert AssertionPlanner().for_expected(text, after, None, None, []) == []
    result = codes(AssertionPlanner().for_expected(text, after, None, "/s", []))
    assert result == [
        "expect(page, 'User can initiate search for gaming laptops via homepage link or search bar.')"
        ".to_have_url(path_pattern('/s'))"
    ]
