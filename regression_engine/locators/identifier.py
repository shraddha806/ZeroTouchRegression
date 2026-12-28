"""Locator identification.

Builds Playwright locator candidates for a captured element and ranks them.
Priority follows Playwright's guidance on resilient, user-facing locators:

    get_by_role > get_by_label > get_by_placeholder > get_by_test_id > CSS > XPath

A candidate that matches exactly one element always beats one that does not,
and a stable candidate beats an unstable one (generated IDs, position-based
paths, names containing changing numbers); within those groups the priority
above decides. The first unique candidate becomes the recommended locator;
when none is unique the element is flagged for review.

Candidates carry structured arguments plus ready-to-use Python and
JavaScript expressions, so the script generator can emit either directly.
"""

import json
import re
from typing import Any

from playwright.async_api import Frame, Locator

from regression_engine.dom.sanitize import has_sensitive_url_param
from regression_engine.models import LOCATOR_PRIORITY, ElementDescriptor, LocatorCandidate, LocatorStrategy
from regression_engine.redaction import Redactor

PLAYWRIGHT_TEST_ID_ATTRIBUTE = "data-testid"
NO_ROLE_LOCATOR = {"generic", "presentation", "none", "paragraph", "group", "region"}
MAX_NAME_LENGTH = 80
CHANGING_NUMBER = re.compile(r"\d{3,}|\d+[.,:/]\d+")


def _q(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _stable_text(value: str) -> bool:
    return len(value) <= MAX_NAME_LENGTH and not CHANGING_NUMBER.search(value)


def make_candidate(strategy: LocatorStrategy, args: dict[str, Any], stable: bool = True, notes: str | None = None,
                   match_count: int | None = None) -> LocatorCandidate:
    if strategy == LocatorStrategy.ROLE:
        py = f"page.get_by_role({_q(args['role'])}, name={_q(args['name'])}, exact=True)"
        js = f"page.getByRole({_q(args['role'])}, {{ name: {_q(args['name'])}, exact: true }})"
    elif strategy == LocatorStrategy.LABEL:
        py = f"page.get_by_label({_q(args['text'])}, exact=True)"
        js = f"page.getByLabel({_q(args['text'])}, {{ exact: true }})"
    elif strategy == LocatorStrategy.PLACEHOLDER:
        py = f"page.get_by_placeholder({_q(args['text'])}, exact=True)"
        js = f"page.getByPlaceholder({_q(args['text'])}, {{ exact: true }})"
    elif strategy == LocatorStrategy.TEST_ID:
        py = f"page.get_by_test_id({_q(args['test_id'])})"
        js = f"page.getByTestId({_q(args['test_id'])})"
    elif strategy == LocatorStrategy.CSS:
        py = f"page.locator({_q(args['selector'])})"
        js = f"page.locator({_q(args['selector'])})"
    else:
        py = f"page.locator({_q('xpath=' + args['selector'])})"
        js = f"page.locator({_q('xpath=' + args['selector'])})"
    return LocatorCandidate(
        strategy=strategy,
        args=args,
        playwright_python=py,
        playwright_js=js,
        match_count=match_count,
        unique=match_count == 1,
        stable=stable,
        notes=notes,
    )


def to_playwright_locator(frame: Frame, candidate: LocatorCandidate) -> Locator:
    a = candidate.args
    if candidate.strategy == LocatorStrategy.ROLE:
        return frame.get_by_role(a["role"], name=a["name"], exact=True)
    if candidate.strategy == LocatorStrategy.LABEL:
        return frame.get_by_label(a["text"], exact=True)
    if candidate.strategy == LocatorStrategy.PLACEHOLDER:
        return frame.get_by_placeholder(a["text"], exact=True)
    if candidate.strategy == LocatorStrategy.TEST_ID:
        return frame.get_by_test_id(a["test_id"])
    if candidate.strategy == LocatorStrategy.CSS:
        return frame.locator(a["selector"])
    return frame.locator("xpath=" + a["selector"])


class LocatorIdentifier:
    def __init__(self, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor({})

    def candidates(self, d: ElementDescriptor, counts: dict[str, Any] | None = None) -> list[LocatorCandidate]:
        """All candidates for an element, in priority order, with in-page match counts where known."""
        counts = counts or {}
        out: list[LocatorCandidate] = []
        if d.role and d.accessible_name and d.role not in NO_ROLE_LOCATOR:
            out.append(make_candidate(
                LocatorStrategy.ROLE, {"role": d.role, "name": d.accessible_name, "exact": True},
                stable=_stable_text(d.accessible_name), match_count=counts.get("role"),
            ))
        if d.label:
            out.append(make_candidate(LocatorStrategy.LABEL, {"text": d.label, "exact": True},
                                      stable=_stable_text(d.label), match_count=counts.get("label")))
        if d.placeholder:
            out.append(make_candidate(LocatorStrategy.PLACEHOLDER, {"text": d.placeholder, "exact": True},
                                      stable=_stable_text(d.placeholder), match_count=counts.get("placeholder")))
        if d.test_id and d.test_id_attribute == PLAYWRIGHT_TEST_ID_ATTRIBUTE:
            out.append(make_candidate(LocatorStrategy.TEST_ID, {"test_id": d.test_id},
                                      match_count=counts.get("test_id")))
        for item in counts.get("css") or []:
            notes = None if item.get("stable", True) else "position-based path; breaks when the page layout changes"
            out.append(make_candidate(LocatorStrategy.CSS, {"selector": item["selector"]}, stable=item.get("stable", True),
                                      notes=notes, match_count=item.get("count")))
        for item in counts.get("xpath") or []:
            notes = None if item.get("stable", True) else "absolute XPath; last resort"
            out.append(make_candidate(LocatorStrategy.XPATH, {"selector": item["selector"]}, stable=item.get("stable", True),
                                      notes=notes, match_count=item.get("count")))
        if not counts.get("css") and d.css_path:
            out.append(make_candidate(LocatorStrategy.CSS, {"selector": d.css_path}, stable=False))
        if not counts.get("xpath") and d.xpath:
            out.append(make_candidate(LocatorStrategy.XPATH, {"selector": d.xpath}, stable=False))
        if d.in_iframe:
            for c in out:
                c.notes = ((c.notes + "; ") if c.notes else "") + "element is inside an iframe"
        return [c for c in out if self._safe(c)]

    def _safe(self, candidate: LocatorCandidate) -> bool:
        """Reject candidates that would put a secret or a token into a test script."""
        text = json.dumps(candidate.args, ensure_ascii=False)
        return self.redactor.text(text) == text and not has_sensitive_url_param(text)

    @staticmethod
    def rank(candidates: list[LocatorCandidate]) -> list[LocatorCandidate]:
        """Order candidates: unique first, then stable, then by locator priority. Drops non-matching ones."""
        kept = [c for c in candidates if c.match_count != 0]
        order = {id(c): i for i, c in enumerate(kept)}
        kept.sort(key=lambda c: (not c.unique, not c.stable, LOCATOR_PRIORITY.index(c.strategy), order[id(c)]))
        for i, c in enumerate(kept, start=1):
            c.rank = i
        return kept

    @staticmethod
    def recommend(ranked: list[LocatorCandidate]) -> tuple[LocatorCandidate | None, bool]:
        """The recommended locator and whether the element needs human review."""
        for c in ranked:
            if c.unique and c.stable:
                return c, False
        for c in ranked:
            if c.unique:
                return c, True
        return (ranked[0] if ranked else None), True


def with_fallback_locators(element):
    """Rebuild locators from the captured descriptor when live verification saved none.

    Dropdown options often disappear before Playwright can verify them, which
    left Salesforce Lightning choices with an empty locator list.
    """
    from regression_engine.models import CapturedElement

    if not isinstance(element, CapturedElement) or element.recommended is not None:
        return element
    identifier = LocatorIdentifier()
    ranked = identifier.rank(identifier.candidates(element.descriptor))
    recommended, needs_review = identifier.recommend(ranked)
    if recommended is None:
        return element
    return element.model_copy(update={
        "locators": ranked,
        "recommended": recommended,
        "needs_review": True if needs_review or not recommended.unique else element.needs_review,
    })
