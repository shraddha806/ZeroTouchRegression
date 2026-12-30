"""Assertions from the original expected results, grounded in captured evidence.

An expected result is plan text ("The Profile settings page is displayed").
It is never turned into an assertion by guessing: each assertion must point
at something the DOM snapshot shows was on the page right after the step,
when the agent judged the expected result as met:

- quoted text ('Profile saved') that was visible, preferably inside the
  element that showed it (status, alert, heading, ...);
- elements named in the text (headings, dialogs, buttons, fields, ...),
  asserted in the state they were observed in (visible, checked, selected
  option, enabled/disabled, empty/filled);
- element kinds named in the text ("the checkbox is checked", "the dialog
  closes") resolved to the element the step used or to the only such
  element on the page;
- elements that disappeared ("closes", "is no longer shown") between the
  previous and the current snapshot;
- the page the step navigated to, when the text talks about a page;
- the page title, when the text talks about the title and quotes words of it;
- facts named in the text (names, dates, numbers: "identifies Neil Armstrong",
  "states 1921") that the page showed, scoped to the main content when they
  were inside it. Text the test case typed itself never counts as a fact.

Each assertion carries the expected result as its failure message.
"""

import json
import re
from dataclasses import dataclass, field

from regression_engine.codegen.common import py
from regression_engine.models import AssertionSource, DomSnapshot, ElementDescriptor

MIN_NAME_LENGTH = 3
LIVE_ROLES = {"status", "alert", "log", "timer", "marquee"}
NAMED_ROLES = {
    "heading", "dialog", "alertdialog", "alert", "status", "img", "link", "button", "tab", "checkbox", "radio",
    "switch", "combobox", "listbox", "textbox", "searchbox", "spinbutton", "slider", "menuitem", "option",
    "navigation", "tabpanel", "cell", "columnheader", "row",
}
ROLE_PRIORITY = ["dialog", "alertdialog", "alert", "status", "heading"]
CHECKABLE = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"}
ROLE_WORDS: dict[str, tuple[set[str], tuple[str, ...]]] = {
    "checkbox": ({"checkbox", "switch"}, ("checkbox", "check box", "tick box", "toggle", "switch")),
    "radio": ({"radio"}, ("radio button", "radio", "option button")),
    "combobox": ({"combobox", "listbox"}, ("dropdown", "drop-down", "drop down", "select box", "combo box", "list box")),
    "textbox": ({"textbox", "searchbox"}, ("text field", "input field", "text box", "textbox", "field", "input")),
    "button": ({"button"}, ("button",)),
    "link": ({"link"}, ("link",)),
    "dialog": ({"dialog", "alertdialog"}, ("dialog", "modal", "popup", "pop-up", "overlay")),
}
DISAPPEAR = re.compile(r"\b(close[sd]?|closing|disappear\w*|dismiss\w*|hidden|hides?|no longer|goes away|gone|removed|vanish\w*)\b")
PAGE_WORDS = re.compile(r"\b(page|screen|redirect\w*|navigat\w*|url|taken to|lands?|opens?|displayed|shown)\b")
SEARCH_INITIATION = re.compile(
    r"\b(initiate search|search for|via (?:homepage link or )?search(?: bar)?|search bar|search results)\b",
    re.IGNORECASE,
)
DISABLED = re.compile(r"\b(disabled|greyed out|grayed out|inactive|not clickable)\b")
ENABLED = re.compile(r"\b(enabled|clickable|active)\b")
EMPTY = re.compile(r"\b(empty|blank|cleared)\b")
FILLED = re.compile(r"\b(filled|entered|populated|contains|shows|displays)\b")
QUOTED = re.compile(r"(?<!\w)'([^']+?)'(?!\w)|\"([^\"]+?)\"|\u201c([^\u201d]+?)\u201d|\u2018([^\u2019]+?)\u2019")
TITLE = re.compile(r"\b(page )?title\b", re.IGNORECASE)
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
FACTS = re.compile(
    rf"\b{MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"            # July 21, 1969
    rf"|\b\d{{1,2}}\s+{MONTH},?\s+\d{{4}}\b"                            # 21 July 1969
    r"|\b[A-Z][\w'\u2019.-]*[a-z0-9][\w'\u2019.-]*(?:\s+(?:of\s+|the\s+|de\s+)?[A-Z0-9][\w'\u2019.-]*)+"  # Neil Armstrong
    r"|\b[A-Z][a-z]{2,}[\w'\u2019-]*\b"                                 # Einstein
    r"|\b\d+(?:[.,]\d+)*%?"                                             # 1921, 30, 25%
)
NOT_FACTS = {
    "ai", "the", "a", "an", "response", "responses", "answer", "user", "page", "chat", "test", "step", "no", "not",
    "all", "any", "each", "every", "is", "are", "does", "do", "if", "when", "full", "record", "verify", "check",
    "identifies", "provides", "states", "mentions", "includes", "contains", "correctly", "accurately", "yes",
}
RESPONSE_TIMEOUT = "max(TIMEOUT_MS, 60_000)"  # generated content (e.g. a chatbot answer) can take a while to appear


@dataclass
class Assertion:
    code: str
    source: AssertionSource
    expected: str | None = None
    target: str | None = None
    emit: bool = True


@dataclass
class Target:
    """An element the step used; `var` is the variable holding its locator in the script."""

    var: str
    descriptor: ElementDescriptor


def norm(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def find_phrase(text: str, phrase: str) -> tuple[int, int] | None:
    phrase = norm(phrase)
    if len(phrase) < MIN_NAME_LENGTH:
        return None
    match = re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text)
    return match.span() if match else None


def element_name(d: ElementDescriptor) -> str | None:
    if d.accessible_name:
        return d.accessible_name
    return d.text if d.role in LIVE_ROLES else None


def path_tab_option(d: ElementDescriptor) -> bool:
    """Salesforce Sales Path tabs are exposed as options named New, Qualification, and so on."""
    classes = set(d.classes or [])
    return d.role == "option" and bool(classes & {"tabHeader", "slds-path__link"})


def snapshot_locator(d: ElementDescriptor, snapshot: DomSnapshot | None) -> str | None:
    """A locator for a snapshot element that was unique among the visible elements."""
    elements = snapshot.interactive_elements if snapshot else [d]
    if d.role and d.accessible_name and d.role in NAMED_ROLES:
        same = [e for e in elements if e.role == d.role and e.accessible_name == d.accessible_name]
        if len(same) == 1:
            return f"page.get_by_role({py(d.role)}, name={py(d.accessible_name)}, exact=True)"
    if d.role in LIVE_ROLES and sum(e.role == d.role for e in elements) == 1:
        return f"page.get_by_role({py(d.role)})"
    if d.id and d.id_stable:
        return f"page.locator({py('[id=' + json.dumps(d.id) + ']')})"
    return None


def state_assertion(locator: str, d: ElementDescriptor, expected_norm: str, message: str) -> str:
    """Assert the element in the state it was observed in."""
    if d.role in CHECKABLE and d.checked is not None:
        return f"expect({locator}, {message}).{'to_be_checked' if d.checked else 'not_to_be_checked'}()"
    if d.tag == "select" and d.selected_option:
        return f"expect({locator}.locator(\"option:checked\"), {message}).to_have_text({py(d.selected_option['text'])})"
    if d.enabled is False and DISABLED.search(expected_norm):
        return f"expect({locator}, {message}).to_be_disabled()"
    if d.enabled and ENABLED.search(expected_norm) and not DISABLED.search(expected_norm):
        return f"expect({locator}, {message}).to_be_enabled()"
    if d.value_present is not None and d.role in ("textbox", "searchbox", "spinbutton"):
        if d.value_present is False and EMPTY.search(expected_norm):
            return f"expect({locator}, {message}).to_be_empty()"
        if d.value_present and FILLED.search(expected_norm):
            return f"expect({locator}, {message}).not_to_be_empty()"
    return f"expect({locator}, {message}).to_be_visible()"


def _same(a: ElementDescriptor, b: ElementDescriptor) -> bool:
    if a.xpath and a.xpath == b.xpath and a.role == b.role:
        return True
    return bool(a.role and a.role == b.role and a.accessible_name and a.accessible_name == b.accessible_name)


@dataclass
class _Plan:
    expected: str
    text: str
    message: str
    claimed: list[tuple[int, int]] = field(default_factory=list)
    out: list[Assertion] = field(default_factory=list)

    def claim(self, span: tuple[int, int] | None) -> bool:
        if span is None or any(span[0] < e and s < span[1] for s, e in self.claimed):
            return False
        self.claimed.append(span)
        return True

    def add(self, code: str, target: str | None = None, source: AssertionSource = AssertionSource.EXPECTED_RESULT,
            emit: bool = True) -> None:
        if all(a.code != code for a in self.out):
            self.out.append(Assertion(code, source, self.expected, target, emit))


def main_content(aria: str | None) -> str | None:
    """The `main` landmark block of an ARIA snapshot, when there is exactly one."""
    lines = (aria or "").splitlines()
    starts = [i for i, line in enumerate(lines) if line.lstrip().startswith("- main")]
    if len(starts) != 1:
        return None
    start = starts[0]
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) <= indent), len(lines))
    return "\n".join(lines[start:end])


DATE = re.compile(rf"^(?:({MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})|(\d{{1,2}})\s+({MONTH}),?\s+(\d{{4}}))$")


def date_pattern(phrase: str) -> str | None:
    """A regular expression matching a date in both "July 21, 1969" and "21 July 1969" forms."""
    match = DATE.match(phrase)
    if not match:
        return None
    month, day, year = (match.group(1), match.group(2), match.group(3)) if match.group(1) else \
        (match.group(5), match.group(4), match.group(6))
    day = rf"0?{int(day)}(?:st|nd|rd|th)?"
    return rf"\b(?:{month}\s+{day},?\s+{year}|{day}\s+{month},?\s+{year})\b"


def fact_phrases(text: str) -> list[str]:
    """Names, dates and numbers in an expected result, in order, without duplicates."""
    found: list[str] = []
    for match in FACTS.finditer(text):
        phrase = match.group(0).strip(" .,'\u2019")
        words = phrase.split()
        while words and words[0].casefold() in NOT_FACTS:
            words.pop(0)
        phrase = " ".join(words)
        if len(phrase) < 2 or phrase.casefold() in NOT_FACTS or (phrase.isdigit() and len(phrase) < 2):
            continue
        if phrase not in found:
            found.append(phrase)
    return found


class AssertionPlanner:
    def __init__(self, typed: list[str] | None = None) -> None:
        """`typed`: text the test case entered itself (e.g. a chat prompt); it is never asserted as a fact."""
        self.typed = [norm(t) for t in typed or [] if t]

    def for_expected(
        self,
        expected: str,
        after: DomSnapshot | None,
        before: DomSnapshot | None,
        navigated_to: str | None,
        targets: list[Target],
        dialog_assertions: list[tuple[str, str]] | None = None,
    ) -> list[Assertion]:
        """Assertions for one expected result. `dialog_assertions` are (message, code) of dialogs the step handled."""
        p = _Plan(expected, norm(expected), py(expected))
        after_elements = list(after.interactive_elements) if after else []
        before_elements = list(before.interactive_elements) if before else []

        def locate(d: ElementDescriptor, snapshot: DomSnapshot | None) -> tuple[str | None, str | None]:
            for target in targets:
                if _same(target.descriptor, d):
                    return target.var, target.var
            loc = snapshot_locator(d, snapshot)
            return loc, loc

        self._title(p, after)
        self._quoted(p, after, after_elements, locate, dialog_assertions or [])
        self._named(p, after, before, after_elements, before_elements, targets, locate)
        self._role_words(p, after, before, after_elements, before_elements, targets, locate)
        self._facts(p, after)
        if navigated_to and (PAGE_WORDS.search(p.text) or SEARCH_INITIATION.search(p.text)):
            p.add(f"expect(page, {p.message}).to_have_url(path_pattern({py(navigated_to)}))", "page")
        return p.out

    def _title(self, p, after) -> None:
        if not after or not after.title or not TITLE.search(p.expected):
            return
        quotes = [next(g for g in m.groups() if g) for m in QUOTED.finditer(p.expected)]
        shown = [q for q in quotes if norm(q) in norm(after.title)]
        if not shown:
            return
        for quote in quotes:
            p.claim(find_phrase(p.text, quote))
        if re.search(r"\bor\b", p.text) and len(quotes) > 1:
            pattern = "|".join(re.escape(q) for q in quotes)
            p.add(f"expect(page, {p.message}).to_have_title(re.compile({py(pattern)}, re.IGNORECASE))", "page")
        else:
            for quote in shown:
                p.add(f"expect(page, {p.message}).to_have_title(re.compile(re.escape({py(quote)}), re.IGNORECASE))", "page")

    def _facts(self, p, after) -> None:
        if not after or not after.aria_snapshot:
            return
        main = norm(main_content(after.aria_snapshot))
        page_text = norm(after.aria_snapshot)
        for phrase in fact_phrases(p.expected):
            span = find_phrase(p.text, phrase)
            if span is None or any(s < span[1] and span[0] < e for s, e in p.claimed):
                continue
            if phrase.casefold() == "none" and "--none--" in p.text:
                continue
            q = norm(phrase)
            if any(find_phrase(t, q) for t in self.typed):
                continue
            pattern = date_pattern(phrase)
            if pattern:
                found = lambda text: re.search(pattern, text, re.IGNORECASE)  # noqa: E731
                expected = f"re.compile({py(pattern)}, re.IGNORECASE)"
            else:
                found = lambda text: find_phrase(text, q)  # noqa: E731
                expected = f"{py(phrase)}, ignore_case=True"
            if main and found(main):
                holder = 'page.get_by_role("main")'
            elif found(page_text):
                holder = 'page.locator("body")'
            else:
                continue
            p.claim(span)
            p.add(f"expect({holder}, {p.message}).to_contain_text({expected}, timeout={RESPONSE_TIMEOUT})", "body")

    def _quoted(self, p, after, after_elements, locate, dialogs) -> None:
        for match in QUOTED.finditer(p.expected):
            quote = next(g for g in match.groups() if g)
            if not p.claim(find_phrase(p.text, quote) or (len(p.text), len(p.text))):
                continue
            q = norm(quote)
            holders = [e for e in after_elements if q in norm(e.text) or q in norm(e.accessible_name)]
            holders.sort(key=lambda e: (ROLE_PRIORITY.index(e.role) if e.role in ROLE_PRIORITY else 99, len(e.text or "")))
            for holder in holders:
                loc, target = locate(holder, after)
                if loc:
                    p.add(f"expect({loc}, {p.message}).to_contain_text({py(quote)})", target)
                    break
            else:
                page_text = norm(after.aria_snapshot if after else "")
                if after and q in page_text:
                    p.add(f"expect(page.locator(\"body\"), {p.message}).to_contain_text({py(quote)})", "body")
                else:
                    for message, code in dialogs:
                        if q in norm(message):
                            p.add(code, "dialog", AssertionSource.DIALOG, emit=False)

    def _named(self, p, after, before, after_elements, before_elements, targets, locate) -> None:
        seen: list[ElementDescriptor] = []
        candidates: list[tuple[str, ElementDescriptor, DomSnapshot | None]] = []
        for d in after_elements + [t.descriptor for t in targets]:
            name = element_name(d)
            if name and d.role in NAMED_ROLES | LIVE_ROLES and not any(_same(d, s) for s in seen):
                seen.append(d)
                candidates.append((name, d, after))
        candidates.sort(key=lambda c: (-len(c[0]), ROLE_PRIORITY.index(c[1].role) if c[1].role in ROLE_PRIORITY else 99))
        for name, d, snapshot in candidates:
            if path_tab_option(d):
                continue
            if d.role == "option" and "option" not in p.text and f'"{name}"' not in p.expected and f"'{name}'" not in p.expected:
                continue
            if re.search(r"\b(no|not|without)\b.*\berror\b", p.text) and name.casefold() in {"username", "password"}:
                continue
            if p.claim(find_phrase(p.text, name)):
                loc, target = locate(d, snapshot)
                if loc:
                    p.add(state_assertion(loc, d, p.text, p.message), target)
        for d in after_elements + [t.descriptor for t in targets]:
            option = d.selected_option.get("text") if d.selected_option else None
            if option and p.claim(find_phrase(p.text, option)):
                loc, target = locate(d, after)
                if loc:
                    p.add(state_assertion(loc, d, p.text, p.message), target)
        if DISAPPEAR.search(p.text):
            for d in before_elements:
                name = element_name(d)
                if name and not any(_same(d, a) for a in after_elements) and p.claim(find_phrase(p.text, name)):
                    loc = snapshot_locator(d, before)
                    if loc:
                        p.add(f"expect({loc}, {p.message}).to_be_hidden()", loc)

    def _role_words(self, p, after, before, after_elements, before_elements, targets, locate) -> None:
        for kind, (roles, words) in ROLE_WORDS.items():
            span = next((s for s in (find_phrase(p.text, w) for w in words) if s), None)
            if span is None or not p.claim(span):
                continue
            if kind == "dialog":
                if DISAPPEAR.search(p.text):
                    for d in before_elements:
                        if d.role in roles and not any(_same(d, a) for a in after_elements):
                            loc = snapshot_locator(d, before)
                            if loc:
                                p.add(f"expect({loc}, {p.message}).to_be_hidden()", loc)
                    continue
                dialogs = [d for d in after_elements if d.role in roles]
                if len(dialogs) == 1:
                    loc, target = locate(dialogs[0], after)
                    if loc:
                        p.add(f"expect({loc}, {p.message}).to_be_visible()", target)
                continue
            used = [t for t in targets if t.descriptor.role in roles]
            if len(used) == 1:
                p.add(state_assertion(used[0].var, used[0].descriptor, p.text, p.message), used[0].var)
                continue
            on_page = [d for d in after_elements if d.role in roles]
            if len(on_page) == 1:
                loc, target = locate(on_page[0], after)
                if loc:
                    p.add(state_assertion(loc, on_page[0], p.text, p.message), target)
