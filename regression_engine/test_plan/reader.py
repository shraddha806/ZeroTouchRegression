"""Test plan reading.

Locates Zero Touch test plans (a file, a file name inside the configured test
plans directory, or a whole directory), parses them and returns the
normalized `TestPlan` representation. Plans are JSON, or Zero Touch's text
export (`.txt` / `.md`, see `text_plan.py`). The plans are treated as
read-only input: this module never writes to or rewrites them.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel

from regression_engine.config import Settings
from regression_engine.models import TestPlan
from regression_engine.test_plan.normalizer import PlanNormalizer
from regression_engine.test_plan.test_data import TestDataResolver
from regression_engine.test_plan.text_plan import TextPlanError, parse_text_plan

TEXT_SUFFIXES = {".txt", ".md"}
PLAN_SUFFIXES = {".json"} | TEXT_SUFFIXES


class TestPlanReadError(Exception):
    def __init__(self, path: Path, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


class ReadOutcome(BaseModel):
    path: Path
    plan: TestPlan | None = None
    error: str | None = None


class TestPlanReader:
    def __init__(self, settings: Settings, env: Mapping[str, str] | None = None) -> None:
        self.settings = settings
        self.normalizer = PlanNormalizer(
            resolver=TestDataResolver(os.environ if env is None else env),
            default_application_url=settings.base_url,
        )

    def discover(self, source: Path | None = None) -> list[Path]:
        """Resolve `source` to a sorted list of plan files.

        `source` may be a file, a directory, or a name relative to the test
        plans directory (with or without `.json`, `.md` or `.txt`). Defaults to the whole
        test plans directory.
        """
        path = self._resolve(source)
        if path.is_dir():
            files = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in PLAN_SUFFIXES)
            if not files:
                raise TestPlanReadError(path, "No test plans (.json, .txt, .md) found in directory.")
            return files
        return [path]

    def read(self, path: Path) -> TestPlan:
        """Read and normalize a single test plan file."""
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise TestPlanReadError(path, f"Cannot read file: {exc.strerror or exc}") from exc
        if not text.strip():
            raise TestPlanReadError(path, "File is empty.")
        warnings = []
        if path.suffix.lower() in TEXT_SUFFIXES:
            try:
                raw, warnings = parse_text_plan(text, source_name=path.stem)
            except TextPlanError as exc:
                raise TestPlanReadError(path, str(exc)) from exc
        else:
            try:
                raw = json.loads(text)
            except json.JSONDecodeError as exc:
                raise TestPlanReadError(path, f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
        try:
            plan = self.normalizer.normalize(raw, source_name=path.stem)
        except ValueError as exc:
            raise TestPlanReadError(path, str(exc)) from exc
        plan.source_path = str(path)
        plan.load_issues.extend(warnings)
        return plan

    def read_all(self, source: Path | None = None) -> list[ReadOutcome]:
        """Read every plan under `source`; one unreadable file does not stop the others."""
        outcomes = []
        for path in self.discover(source):
            try:
                outcomes.append(ReadOutcome(path=path, plan=self.read(path)))
            except TestPlanReadError as exc:
                outcomes.append(ReadOutcome(path=path, error=exc.message))
        return outcomes

    def _resolve(self, source: Path | None) -> Path:
        if source is None:
            candidates = [self.settings.test_plans_dir]
        else:
            in_dir = self.settings.test_plans_dir / source
            candidates = [source, in_dir, *(in_dir.with_name(in_dir.name + s) for s in sorted(PLAN_SUFFIXES))]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        raise TestPlanReadError(candidates[0], "Test plan file or directory not found.")
