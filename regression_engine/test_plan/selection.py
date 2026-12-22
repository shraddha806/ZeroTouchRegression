"""Selecting test cases across one or more plans.

Supports running a complete suite (no filter), specific test cases by ID,
or test cases by tag. Unknown IDs are an error unless at least one of the
plans contains them, so a typo never silently runs nothing.
"""

from collections.abc import Sequence

from regression_engine.models import TestCaseSelectionError, TestPlan


def select_test_cases(
    plans: Sequence[TestPlan],
    case_ids: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
) -> list[TestPlan]:
    """Filter plans to the requested test cases, dropping plans left with none."""
    if case_ids:
        known = {c.id.casefold() for plan in plans for c in plan.test_cases}
        unknown = sorted(c for c in case_ids if c.casefold() not in known)
        if unknown:
            raise TestCaseSelectionError(f"Test case(s) not found in any plan: {', '.join(unknown)}")

    if not case_ids and not tags:
        return list(plans)

    selected = [plan.select(case_ids, tags, strict=False) for plan in plans]
    selected = [plan for plan in selected if plan.test_cases]
    if not selected:
        raise TestCaseSelectionError("No test cases match the given filters.")
    return selected
