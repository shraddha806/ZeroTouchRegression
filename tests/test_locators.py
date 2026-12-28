from regression_engine.dom.capture import RecordedEvent
from regression_engine.dom.interactions import group_events, infer_action
from regression_engine.dom.sanitize import sanitize_aria_snapshot, sanitize_url
from regression_engine.locators.identifier import LocatorIdentifier, make_candidate
from regression_engine.locators.store import LocatorStore
from regression_engine.models import ElementDescriptor, LocatorMap, LocatorStrategy
from regression_engine.redaction import Redactor


def descriptor(**values) -> ElementDescriptor:
    return ElementDescriptor(**{"tag": "input", **values})


def event(type_, ref, **descriptor_values) -> RecordedEvent:
    payload = {"type": type_, "ref": ref, "url": "http://app/login", "details": {"trusted": True}}
    if descriptor_values:
        payload["descriptor"] = {"tag": "input", **descriptor_values}
    return RecordedEvent(payload, None)


def test_candidates_follow_locator_priority():
    d = descriptor(type="text", role="textbox", accessible_name="Email", label="Email", placeholder="you@example.com",
                   test_id="email", test_id_attribute="data-testid", xpath="/html/body/input")
    counts = {"role": 1, "label": 1, "placeholder": 1, "test_id": 1,
              "css": [{"selector": "#email", "count": 1, "stable": True}],
              "xpath": [{"selector": "//input[@id='email']", "count": 1, "stable": True}]}
    identifier = LocatorIdentifier()

    ranked = identifier.rank(identifier.candidates(d, counts))

    assert [c.strategy for c in ranked] == [LocatorStrategy.ROLE, LocatorStrategy.LABEL, LocatorStrategy.PLACEHOLDER,
                                           LocatorStrategy.TEST_ID, LocatorStrategy.CSS, LocatorStrategy.XPATH]
    assert ranked[0].playwright_python == 'page.get_by_role("textbox", name="Email", exact=True)'
    assert ranked[0].playwright_js == 'page.getByRole("textbox", { name: "Email", exact: true })'
    assert ranked[3].playwright_python == 'page.get_by_test_id("email")'
    assert ranked[5].playwright_python == 'page.locator("xpath=//input[@id=\'email\']")'
    recommended, review = identifier.recommend(ranked)
    assert recommended is ranked[0] and not review


def test_unique_and_stable_candidates_win_over_priority():
    d = descriptor(tag="button", role="button", accessible_name="Delete", xpath="/html/body/button[3]")
    counts = {"role": 3, "css": [{"selector": "#delete-42", "count": 1, "stable": True},
                                 {"selector": "button:nth-of-type(3)", "count": 1, "stable": False}]}
    identifier = LocatorIdentifier()

    ranked = identifier.rank(identifier.candidates(d, counts))
    recommended, review = identifier.recommend(ranked)

    assert recommended.args == {"selector": "#delete-42"} and not review
    role = next(c for c in ranked if c.strategy == LocatorStrategy.ROLE)
    assert not role.unique and all(c.unique for c in ranked[: role.rank - 1])


def test_no_unique_locator_needs_review_and_zero_matches_are_dropped():
    d = descriptor(tag="button", role="button", accessible_name="Edit")
    counts = {"role": 4, "css": [{"selector": "button.edit", "count": 0, "stable": True}], "xpath": []}
    identifier = LocatorIdentifier()

    ranked = identifier.rank(identifier.candidates(d, counts))
    recommended, review = identifier.recommend(ranked)

    assert all(c.match_count != 0 for c in ranked)
    assert recommended.strategy == LocatorStrategy.ROLE and review


def test_changing_names_are_unstable_and_other_test_id_attributes_become_css():
    d = descriptor(tag="a", role="link", accessible_name="Order #100234", test_id="order", test_id_attribute="data-cy")
    candidates = LocatorIdentifier().candidates(d, {"role": 1, "css": [{"selector": '[data-cy="order"]', "count": 1}]})

    assert candidates[0].strategy == LocatorStrategy.ROLE and candidates[0].stable is False
    assert not any(c.strategy == LocatorStrategy.TEST_ID for c in candidates)


def test_candidates_never_contain_secrets_or_tokens():
    d = descriptor(tag="a", role="link", accessible_name="Hello Secr3t!pass")
    counts = {"role": 1, "css": [{"selector": 'a[href="/reset?token=abc"]', "count": 1},
                                 {"selector": "#reset", "count": 1}]}

    candidates = LocatorIdentifier(Redactor({"password": "Secr3t!pass"})).candidates(d, counts)

    assert [c.args for c in candidates] == [{"selector": "#reset"}]


def test_special_characters_are_quoted_for_python_and_js():
    candidate = make_candidate(LocatorStrategy.ROLE, {"role": "button", "name": 'Say "hi"\\now', "exact": True})

    assert candidate.playwright_python == r'page.get_by_role("button", name="Say \"hi\"\\now", exact=True)'


def test_sanitize_url_removes_credentials_from_query_and_fragment():
    assert sanitize_url("https://app/cb?code=xyz&page=2#access_token=abc") == "https://app/cb?code=REDACTED&page=2#REDACTED"
    assert sanitize_url("https://app/items?page=2") == "https://app/items?page=2"


def test_aria_snapshot_field_values_are_stripped():
    aria = "\n".join([
        '- textbox "Username":',
        "  - text: alice",
        '- textbox "Email": bob@example.com',
        '- textbox "Password" [disabled]: hunter22',
        '- button "Sign in"',
        '- combobox "Country":',
        '  - option "Germany" [selected]',
    ])

    cleaned = sanitize_aria_snapshot(aria, Redactor({}))

    assert "alice" not in cleaned and "bob@example.com" not in cleaned and "hunter22" not in cleaned
    assert '- textbox "Password" [disabled]' in cleaned
    assert '- button "Sign in"' in cleaned and 'option "Germany" [selected]' in cleaned


def test_events_group_into_interactions():
    events = [
        event("click", "r1", type="text", role="textbox", value_present=False),
        event("input", "r1", type="text", role="textbox", value_present=True),
        event("keydown", "r1", type="text", role="textbox"),
        event("click", "r2", tag="button", role="button"),
        RecordedEvent({"type": "submit", "ref": "r3", "descriptor": {"tag": "form"}, "details": {}}, None),
        event("click", "r4", type="checkbox", role="checkbox", checked=False),
        event("change", "r4", type="checkbox", role="checkbox", checked=False),
    ]
    events[2].payload["details"]["key"] = "Enter"

    groups = group_events(events)
    actions = [infer_action(g) for g in groups]

    assert [a for a, _ in actions] == ["fill", "press", "click", "uncheck"]
    assert actions[0][1]["value_present"] is True
    assert actions[1][1]["keys"] == ["Enter"]
    assert actions[2][1]["submits_form"] is True and groups[2].last.ref == "r2"


def test_lightning_combobox_uses_the_field_name_not_the_displayed_value():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    xpath = make_candidate(
        LocatorStrategy.XPATH, {"selector": "//button[normalize-space(.)='--None--']"}, match_count=3,
    )
    element = CapturedElement(
        ref="E38",
        descriptor=descriptor(
            tag="button", role="combobox", accessible_name="Type", text="--None--", label="*Type",
        ),
        locators=[xpath],
        recommended=xpath,
    )

    expression = locator_expression(element)

    assert "get_by_role(\"combobox\", name='Type', exact=True)" in expression
    assert "--None--" not in expression
    compile(expression, "<locator>", "eval")


def test_product_search_keeps_its_placeholder_locator():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    placeholder = make_candidate(
        LocatorStrategy.PLACEHOLDER, {"text": "Search Products...", "exact": True}, match_count=1,
    )
    element = CapturedElement(
        ref="E62",
        descriptor=descriptor(
            tag="input", type="text", role="combobox",
            accessible_name="Search Products GenWatt Diesel 1000kW",
            placeholder="Search Products...",
        ),
        locators=[placeholder],
        recommended=placeholder,
    )

    expression = locator_expression(element)

    assert "Search Products..." in expression
    assert "GenWatt" not in expression


def test_related_list_actions_use_the_accessible_name():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    css = make_candidate(
        LocatorStrategy.CSS, {"selector": "a.slds-button.slds-button_icon-small"}, match_count=8,
    )
    element = CapturedElement(
        ref="E54",
        descriptor=descriptor(
            tag="a", role="button", accessible_name="Show actions for Quotes", text="Show actions for Quotes",
        ),
        locators=[css],
        recommended=css,
    )

    expression = locator_expression(element)

    assert expression == "page.get_by_role('button', name='Show actions for Quotes', exact=True)"


def test_line_item_save_is_not_the_record_edit_save_button():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    role = make_candidate(LocatorStrategy.ROLE, {"role": "button", "name": "Save", "exact": True}, match_count=1)
    element = CapturedElement(
        ref="E69",
        descriptor=descriptor(tag="button", role="button", accessible_name="Save", text="Save"),
        locators=[role],
        recommended=role,
    )

    expression = locator_expression(element)

    assert expression == 'page.get_by_role("button", name="Save", exact=True)'
    assert "SaveEdit" not in expression


def test_record_edit_save_keeps_the_save_edit_button():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    element = CapturedElement(
        ref="E53",
        descriptor=descriptor(tag="button", role="button", accessible_name="Save", text="Save", name="SaveEdit"),
        locators=[],
        recommended=None,
    )

    assert locator_expression(element) == 'page.locator("button[name=\'SaveEdit\']")'


def test_add_products_uses_the_button_role():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    xpath = make_candidate(
        LocatorStrategy.XPATH, {"selector": "//a[normalize-space(.)='Add Products']"}, match_count=1,
    )
    element = CapturedElement(
        ref="E63",
        descriptor=descriptor(
            tag="a", role="button", accessible_name="Add Products", text="Add Products",
            href="javascript:void(0);",
        ),
        locators=[xpath],
        recommended=xpath,
    )

    assert locator_expression(element) == 'page.get_by_role("button", name="Add Products", exact=True)'


def test_quantity_edit_does_not_depend_on_the_captured_item_label():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    role = make_candidate(
        LocatorStrategy.ROLE, {"role": "button", "name": "Edit Quantity: Item null", "exact": True}, match_count=1,
    )
    element = CapturedElement(
        ref="E67",
        descriptor=descriptor(
            tag="button", role="button", accessible_name="Edit Quantity: Item null",
            text="Edit Quantity: Item null",
        ),
        locators=[role],
        recommended=role,
    )

    expression = locator_expression(element)

    assert expression == 'page.get_by_role("button", name=re.compile(r"^Edit Quantity"))'


def test_style_only_fallback_is_not_unioned_with_a_unique_button():
    from regression_engine.codegen.steps import locator_expression
    from regression_engine.models import CapturedElement

    role = make_candidate(LocatorStrategy.ROLE, {"role": "button", "name": "Convert", "exact": True}, match_count=1)
    css = make_candidate(LocatorStrategy.CSS, {"selector": "button.slds-button.slds-button_brand"}, match_count=1)
    xpath = make_candidate(LocatorStrategy.XPATH, {"selector": "//button[normalize-space(.)='Convert']"}, match_count=1)
    element = CapturedElement(
        ref="E26",
        descriptor=descriptor(tag="button", role="button", accessible_name="Convert", text="Convert",
                              classes=["slds-button", "slds-button_brand"]),
        locators=[role, css, xpath],
        recommended=role,
    )

    expression = locator_expression(element)

    assert expression == (
        'page.get_by_role("button", name="Convert", exact=True)'
        '.or_(page.locator("xpath=//button[normalize-space(.)=\'Convert\']"))'
    )
    assert "slds-button_brand" not in expression


def test_missing_locators_are_rebuilt_from_the_descriptor():
    from regression_engine.locators.identifier import with_fallback_locators
    from regression_engine.models import CapturedElement

    element = CapturedElement(
        ref="E17",
        descriptor=descriptor(tag="lightning-base-combobox-item", role="option", accessible_name="Immediate",
                              css_path="lightning-base-combobox-item", xpath="/lightning-base-combobox-item"),
        locators=[],
        recommended=None,
        needs_review=True,
    )
    recovered = with_fallback_locators(element)
    assert recovered.recommended is not None
    assert recovered.recommended.playwright_python == 'page.get_by_role("option", name="Immediate", exact=True)'


def test_store_does_not_reuse_a_recycled_option_with_a_new_name(tmp_path):
    store = LocatorStore(tmp_path / "locators.json", LocatorMap(run_id="r", plan_id="p", test_case_id="c",
                                                                 test_case_name="n"), Redactor({}))
    yes = make_candidate(LocatorStrategy.ROLE, {"role": "option", "name": "Yes", "exact": True}, match_count=1)
    phone = make_candidate(LocatorStrategy.ROLE, {"role": "option", "name": "Phone", "exact": True}, match_count=1)
    first = store.register("node-1", "http://app/lead", descriptor(tag="div", role="option", accessible_name="Yes"),
                           [yes], yes, False, "S4")
    second = store.register("node-1", "http://app/lead", descriptor(tag="div", role="option", accessible_name="Phone"),
                            [phone], phone, False, "S4")
    assert first != second
    assert store.map.elements[first].descriptor.accessible_name == "Yes"
    assert store.map.elements[second].descriptor.accessible_name == "Phone"


def test_store_reuses_references_for_the_same_element(tmp_path):
    store = LocatorStore(tmp_path / "locators.json", LocatorMap(run_id="r", plan_id="p", test_case_id="c",
                                                                 test_case_name="n"), Redactor({}))
    candidate = make_candidate(LocatorStrategy.ROLE, {"role": "button", "name": "Save", "exact": True}, match_count=1)
    d = descriptor(tag="button")

    first = store.register("doc1-1", "http://app/profile", d, [candidate], candidate, False, "S1")
    again = store.register("doc2-7", "http://app/profile?x=1", d, [candidate], candidate, False, "S4")
    other = store.register("doc2-8", "http://app/other", d, [candidate], candidate, False, "S5")
    store.save()

    assert first == again == "E1" and other == "E2"
    assert store.map.elements["E1"].used_in_steps == ["S1", "S4"]
    assert (tmp_path / "locators.json").is_file()
