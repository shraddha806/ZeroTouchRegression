"""Execution history: one JSON line per test case per regression run.

    output/history/executions.jsonl

The file is append-only; earlier entries are never rewritten. A line that
cannot be parsed (e.g. a run killed mid-write) is skipped when reading.
"""

import json
from pathlib import Path

from pydantic import ValidationError

from regression_engine.models import CaseStatus, HistoryEntry


class ExecutionHistory:
    def __init__(self, history_dir: Path) -> None:
        self.path = history_dir / "executions.jsonl"

    def append(self, entry: HistoryEntry) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json() + "\n")

    def entries(self, plan_id: str | None = None, case_id: str | None = None) -> list[HistoryEntry]:
        """Matching entries, oldest first."""
        if not self.path.is_file():
            return []
        found = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                entry = HistoryEntry.model_validate(json.loads(line))
            except (json.JSONDecodeError, ValidationError):
                continue
            if plan_id and entry.plan_id != plan_id:
                continue
            if case_id and entry.test_case_id.casefold() != case_id.casefold():
                continue
            found.append(entry)
        return found

    def last_status(self, plan_id: str, case_id: str) -> CaseStatus | None:
        entries = self.entries(plan_id, case_id)
        return entries[-1].status if entries else None
