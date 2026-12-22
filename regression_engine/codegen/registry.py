"""Versioned storage of generated scripts.

    generated_scripts/
        index.json                         # every test case -> its latest script
        <plan_id>/<test_case_id>/
            manifest.json                  # all versions, newest last
            test_<case>_v001.py
            test_<case>_v002.py

Versions are never overwritten. A new version is created only when the
script's content changes; regenerating an identical script from a newer run
records that run under `confirmed_by_runs` of the latest version instead.

The manifest also records approvals, the first and last execution of each
version by the Playwright execution engine, versions created by the
recovery engine (`recovery`) and withdrawn versions (corrections that failed
validation; never executed). Script files are never modified after they are
written.
"""

import json
from pathlib import Path

from pydantic import ValidationError

from regression_engine.codegen.common import slug
from regression_engine.models import ScriptApproval, ScriptExecutionRecord, ScriptManifest, ScriptVersion
from regression_engine.utils import safe_name, utc_now, write_json

INDEX_FILE = "index.json"
MANIFEST_FILE = "manifest.json"


class ScriptRegistry:
    def __init__(self, scripts_dir: Path) -> None:
        self.root = scripts_dir

    def case_dir(self, plan_id: str, case_id: str) -> Path:
        return self.root / safe_name(plan_id) / safe_name(case_id)

    def manifest(self, plan_id: str, case_id: str, case_name: str) -> ScriptManifest:
        path = self.case_dir(plan_id, case_id) / MANIFEST_FILE
        if path.is_file():
            try:
                return ScriptManifest.model_validate_json(path.read_text(encoding="utf-8"))
            except (ValidationError, ValueError) as exc:
                raise RuntimeError(f"{path} is corrupt; move it away to start a new version history: {exc}") from exc
        return ScriptManifest(plan_id=plan_id, test_case_id=case_id, test_case_name=case_name)

    def existing(self, plan_id: str, case_id: str) -> ScriptManifest | None:
        """The manifest of a test case, or None if it has no executable script version."""
        manifest = self.manifest(plan_id, case_id, case_id)
        return manifest if manifest.latest else None

    def script_path(self, manifest: ScriptManifest, version: ScriptVersion) -> Path:
        return self.case_dir(manifest.plan_id, manifest.test_case_id) / version.file

    def approve(self, manifest: ScriptManifest, version: ScriptVersion, approval: ScriptApproval) -> None:
        version.approval = approval
        self._save(manifest)

    def withdraw(self, manifest: ScriptManifest, version: ScriptVersion, reason: str) -> None:
        """Keep the version in the history but never execute it; the previous version becomes current again."""
        version.withdrawn = reason
        self._save(manifest)

    def record_execution(self, manifest: ScriptManifest, version: ScriptVersion, record: ScriptExecutionRecord) -> None:
        if version.first_execution is None:
            version.first_execution = record
        version.last_execution = record
        self._save(manifest)

    @staticmethod
    def file_name(case_id: str, version: int) -> str:
        return f"test_{slug(case_id)}_v{version:03d}.py"

    def confirm(self, manifest: ScriptManifest, run_id: str) -> Path:
        latest = manifest.latest
        if run_id != latest.source_run_id and run_id not in latest.confirmed_by_runs:
            latest.confirmed_by_runs.append(run_id)
        self._save(manifest)
        return self.case_dir(manifest.plan_id, manifest.test_case_id) / latest.file

    def add(self, manifest: ScriptManifest, version: ScriptVersion, source: str) -> Path:
        directory = self.case_dir(manifest.plan_id, manifest.test_case_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / version.file
        if path.exists():
            raise RuntimeError(f"{path} already exists; script versions are never overwritten")
        path.write_text(source, encoding="utf-8")
        manifest.versions.append(version)
        manifest.latest_version = version.version
        self._save(manifest)
        return path

    def _save(self, manifest: ScriptManifest) -> None:
        directory = self.case_dir(manifest.plan_id, manifest.test_case_id)
        write_json(directory / MANIFEST_FILE, manifest.model_dump(mode="json"))
        index_path = self.root / INDEX_FILE
        index = {"scripts": {}}
        if index_path.is_file():
            try:
                index = json.loads(index_path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        latest = manifest.latest
        if latest is None:
            index.setdefault("scripts", {}).pop(f"{manifest.plan_id}/{manifest.test_case_id}", None)
            index["updated_at"] = utc_now().isoformat()
            write_json(index_path, index)
            return
        index.setdefault("scripts", {})[f"{manifest.plan_id}/{manifest.test_case_id}"] = {
            "plan_id": manifest.plan_id,
            "test_case_id": manifest.test_case_id,
            "test_case_name": manifest.test_case_name,
            "latest_version": manifest.latest_version,
            "script": (directory / latest.file).relative_to(self.root).as_posix(),
            "manifest": (directory / MANIFEST_FILE).relative_to(self.root).as_posix(),
            "generated_at": latest.generated_at.isoformat(),
            "review_required": latest.review_required,
            "approved_by": latest.approval.approved_by if latest.approval else None,
            "last_execution": latest.last_execution.model_dump(mode="json") if latest.last_execution else None,
        }
        index["updated_at"] = utc_now().isoformat()
        write_json(index_path, index)
