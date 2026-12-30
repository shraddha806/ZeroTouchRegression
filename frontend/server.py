"""Demo server. It shows saved results and can start the existing pipeline commands."""

from __future__ import annotations

import json
import re
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from approvals import approve_waiting, waiting_approvals
from run_control import start_run, status as run_status, stop_run, submit_code

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = Path(__file__).resolve().parent
OUTPUT = ROOT / "output"
PLANS = ROOT / "test_plans"
PORT = 8765

SECRET_LINE = re.compile(
    r"(?im)^(\s*(?:password|passwd|pwd|username|user name|api[_-]?key|token)\s*[:=]\s*).+$"
)
SECRET_JSON = re.compile(r'(?i)("(password|passwd|pwd|username|api_key|token)"\s*:\s*")[^"]*(")')
SECRET_INLINE = re.compile(
    r"(?i)\b((?:password|passwd|pwd|username|user name|api[_-]?key|token)\s*[:=]\s*)\S+"
)
RUN_ID = re.compile(r"^[A-Za-z0-9._-]+$")
RUNS = OUTPUT / "runs"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def safe_under(base: Path, relative: str) -> Path | None:
    target = (base / relative).resolve()
    try:
        target.relative_to(base.resolve())
    except ValueError:
        return None
    return target if target.is_file() else None


def redact(text: str) -> str:
    text = SECRET_LINE.sub(r"\1[hidden]", text)
    text = SECRET_JSON.sub(r"\1[hidden]\3", text)
    return SECRET_INLINE.sub(r"\1[hidden]", text)


def plan_title(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(text)
            return data.get("name") or data.get("plan_id") or path.stem
        except json.JSONDecodeError:
            return path.stem
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped
    return path.stem


CASE_HEAD = re.compile(r"(?im)^(?:###\s*)?TEST CASE\s+(\S+)\s*:\s*(.+)$")
STEP_HEAD = re.compile(r"(?im)^\s*(?:\*\*)?STEP\s+\d+\s*:\s*(.+?)(?:\*\*)?\s*$")
EXPECTED_HEAD = re.compile(r"(?im)^\s*(?:\*\*)?Expected Result(?:\s*\(high level\))?\s*:\s*(?:\*\*)?\s*(.*)$")


def _case_block_details(block: str) -> dict:
    expected = []
    steps = []
    lines = block.splitlines()
    collecting = False
    for line in lines:
        step = STEP_HEAD.match(line)
        if step:
            title = step.group(1).strip().strip("*").strip()
            if title:
                steps.append(redact(title))
            collecting = False
            continue
        heading = EXPECTED_HEAD.match(line)
        if heading:
            collecting = True
            same = heading.group(1).strip().strip("*").strip()
            if same:
                expected.append(redact(same))
            continue
        if not collecting:
            continue
        stripped = line.strip().strip("*").strip()
        if not stripped or stripped.startswith("---") or stripped.startswith("===") or stripped.upper().startswith("STEP "):
            if expected:
                collecting = False
            continue
        if stripped.startswith("#") or stripped.endswith(":") and not stripped.startswith("-"):
            collecting = False
            continue
        expected.append(redact(stripped.lstrip("- ").strip()))
    return {"expected": [item for item in expected if item], "steps": steps}


def plan_case_details(path: Path) -> list[dict]:
    text = redact(path.read_text(encoding="utf-8", errors="replace"))
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
        cases = []
        for case in data.get("test_cases") or []:
            steps = []
            for step in case.get("steps") or []:
                title = str(step.get("description") or step.get("action") or step.get("id") or "").strip()
                if title:
                    steps.append(redact(title))
            expected = [redact(str(item)) for item in case.get("expected_results") or case.get("expected") or [] if str(item).strip()]
            cases.append({
                "id": case.get("id") or "",
                "name": case.get("title") or case.get("name") or case.get("id") or "",
                "expected": expected,
                "steps": steps,
            })
        return cases
    matches = list(CASE_HEAD.finditer(text))
    cases = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        detail = _case_block_details(text[match.end():end])
        cases.append({
            "id": match.group(1).strip(),
            "name": match.group(2).strip(),
            "expected": detail["expected"],
            "steps": detail["steps"],
        })
    return cases


def plan_cases(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
        cases = []
        for case in data.get("test_cases") or []:
            cases.append({
                "id": case.get("id") or "",
                "name": case.get("title") or case.get("name") or case.get("id") or "",
            })
        return cases
    cases = []
    for match in re.finditer(r"(?im)^(?:###\s*)?TEST CASE\s+(\S+)\s*:\s*(.+)$", text):
        cases.append({"id": match.group(1).strip(), "name": match.group(2).strip()})
    return cases


def report_files() -> list[Path]:
    folder = OUTPUT / "reports"
    if not folder.is_dir():
        return []
    files = [p for p in folder.glob("playwright_*_*.json") if p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def run_summary(path: Path) -> dict:
    data = read_json(path)
    summary = data.get("summary") or {}
    return {
        "file": path.name,
        "run_id": data.get("run_id"),
        "plan_id": data.get("plan_id"),
        "plan_name": data.get("plan_name") or data.get("plan_id"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "duration_ms": data.get("duration_ms"),
        "summary": {
            "total": summary.get("total", 0),
            "passed": summary.get("passed", 0),
            "failed": summary.get("failed", 0),
            "error": summary.get("error", 0),
            "blocked": summary.get("blocked", 0),
        },
    }


def plain_reason(reason: str | None, kind: str = "script") -> str:
    if not reason:
        return ""
    who = "The AI agent" if kind == "ai" else "The script"
    full = re.sub(r"\s+", " ", reason).lower()
    text = reason.split("Call log:")[0].strip()
    text = re.sub(r"\s+", " ", text)
    lowered = text.lower()
    if "new quote" in full and "timeout" in full:
        return f"{who} stopped because it could not click New Quote."
    if "timeout" in lowered:
        return f"{who} stopped because a button or field did not become ready in time."
    if "expected to be checked" in lowered:
        return f"{who} stopped because a required option was not selected."
    if "not found" in lowered:
        return f"{who} stopped because it could not find something the test expected."
    if "awaiting approval" in lowered:
        return "This script is waiting for approval, so it was not run."
    return redact(text)[:220]


def case_reason(item: dict) -> str:
    parts = [item.get("reason") or ""]
    artifacts = item.get("artifacts_dir")
    failure = Path(artifacts) / "failure.json" if artifacts else None
    if failure and failure.is_file():
        saved = read_json(failure)
        for failed in saved.get("failed_steps") or []:
            parts.append(failed.get("description") or "")
            parts.append(failed.get("error") or "")
    return plain_reason(" ".join(parts))


def case_card(item: dict) -> dict:
    reproduction = item.get("reproduction") or {}
    return {
        "id": item.get("test_case_id"),
        "name": item.get("test_case_name") or item.get("test_case_id"),
        "status": item.get("status"),
        "reason": case_reason(item),
        "duration_ms": item.get("duration_ms"),
        "script_duration_ms": item.get("script_duration_ms"),
        "ai_duration_ms": reproduction.get("ai_duration_ms"),
        "script_version": item.get("script_version"),
        "reproduced": reproduction.get("reproduced"),
    }


def media_url(path_text: str | None) -> str | None:
    if not path_text:
        return None
    path = Path(path_text)
    if not path.is_absolute():
        path = ROOT / path
    try:
        relative = path.resolve().relative_to(OUTPUT.resolve())
    except ValueError:
        return None
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} or not path.is_file():
        return None
    return "/media/" + relative.as_posix()


def case_detail(report: dict, case_id: str) -> dict | None:
    item = next((row for row in report.get("results") or [] if row.get("test_case_id") == case_id), None)
    if item is None:
        return None
    steps = []
    for step in item.get("steps") or []:
        description = (step.get("description") or "").strip().splitlines()
        steps.append({
            "id": step.get("step_id"),
            "title": description[0] if description else step.get("step_id"),
            "status": step.get("status"),
            "duration_ms": step.get("duration_ms"),
            "setup": str(step.get("step_id") or "").startswith("SETUP-") or step.get("step_id") == "START",
        })
    shots = []
    for shot in item.get("screenshots") or []:
        url = media_url(shot)
        if url:
            shots.append(url)
    for failed in item.get("failed_steps") or []:
        url = media_url(failed.get("screenshot"))
        if url and url not in shots:
            shots.append(url)
    detail = case_card(item)
    detail["steps"] = steps
    detail["screenshots"] = shots
    detail["expected"] = []
    for step in item.get("steps") or []:
        if str(step.get("step_id") or "").startswith("SETUP-") or step.get("step_id") == "START":
            continue
        for expected in step.get("expected_results") or []:
            detail["expected"].append(expected)
    return detail


def ai_status(value: str | None) -> str:
    return (value or "unknown").upper()


def ai_executions(run_dir: Path) -> list[tuple[Path, dict]]:
    rows = []
    if not run_dir.is_dir():
        return rows
    for case_dir in sorted(run_dir.iterdir()):
        execution = case_dir / "execution.json"
        if case_dir.is_dir() and execution.is_file():
            rows.append((case_dir, read_json(execution)))
    return rows


def ai_run_dirs() -> list[Path]:
    if not RUNS.is_dir():
        return []
    folders = []
    for path in RUNS.iterdir():
        if path.is_dir() and not path.name.startswith("rec-") and ai_executions(path):
            folders.append(path)
    folders.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return folders


def ai_steps(data: dict) -> list[dict]:
    return list(data.get("setup_step_results") or []) + list(data.get("step_results") or [])


def ai_case_reason(data: dict) -> str:
    parts = [data.get("error") or ""]
    for step in ai_steps(data):
        if str(step.get("status") or "").lower() in {"failed", "error"}:
            parts.append(step.get("error") or "")
            parts.append((step.get("description") or "").splitlines()[0] if step.get("description") else "")
            break
    return plain_reason(" ".join(part for part in parts if part), "ai")


def ai_case_card(data: dict) -> dict:
    return {
        "id": data.get("test_case_id"),
        "name": data.get("name") or data.get("test_case_id"),
        "status": ai_status(data.get("status")),
        "reason": ai_case_reason(data),
        "duration_ms": data.get("duration_ms"),
        "kind": "ai",
    }


def ai_run_summary(run_dir: Path) -> dict:
    cases = [data for _, data in ai_executions(run_dir)]
    plans = sorted({data.get("plan_id") or "" for data in cases if data.get("plan_id")})
    statuses = [ai_status(data.get("status")) for data in cases]
    finished = [data.get("finished_at") for data in cases if data.get("finished_at")]
    started = [data.get("started_at") for data in cases if data.get("started_at")]
    return {
        "file": run_dir.name,
        "run_id": run_dir.name,
        "kind": "ai",
        "plan_id": ", ".join(plans) or run_dir.name,
        "plan_name": ", ".join(plans) or run_dir.name,
        "started_at": min(started) if started else None,
        "finished_at": max(finished) if finished else None,
        "duration_ms": sum(int(data.get("duration_ms") or 0) for data in cases),
        "summary": {
            "total": len(cases),
            "passed": statuses.count("PASSED"),
            "failed": statuses.count("FAILED"),
            "error": statuses.count("ERROR"),
            "blocked": statuses.count("BLOCKED") + statuses.count("SKIPPED"),
        },
    }


def ai_shot(case_dir: Path, shot: str | None) -> str | None:
    if not shot:
        return None
    path = Path(shot)
    if not path.is_absolute():
        path = case_dir / shot
    return media_url(str(path))


def ai_case_detail(run_dir: Path, case_id: str) -> dict | None:
    match = next(((folder, data) for folder, data in ai_executions(run_dir) if data.get("test_case_id") == case_id), None)
    if match is None:
        return None
    case_dir, data = match
    steps = []
    expected = []
    shots = []
    for step in data.get("setup_step_results") or []:
        description = redact((step.get("description") or "").strip()).splitlines()
        steps.append({
            "id": step.get("step_id"),
            "title": description[0] if description else step.get("step_id"),
            "status": ai_status(step.get("status")),
            "duration_ms": step.get("duration_ms"),
            "setup": True,
        })
        if str(step.get("status") or "").lower() in {"failed", "error"}:
            for shot in step.get("screenshots") or []:
                url = ai_shot(case_dir, shot)
                if url and url not in shots:
                    shots.append(url)
    for step in data.get("step_results") or []:
        description = redact((step.get("description") or "").strip()).splitlines()
        steps.append({
            "id": step.get("step_id"),
            "title": description[0] if description else step.get("step_id"),
            "status": ai_status(step.get("status")),
            "duration_ms": step.get("duration_ms"),
            "setup": False,
        })
        if step.get("expected_result"):
            expected.append(redact(step["expected_result"]))
        for shot in step.get("screenshots") or []:
            url = ai_shot(case_dir, shot)
            if url and url not in shots:
                shots.append(url)
    for shot in data.get("screenshots") or []:
        url = ai_shot(case_dir, shot)
        if url and url not in shots:
            shots.append(url)
    failure_shots = [url for url in shots if "failure" in url]
    shots = failure_shots + [url for url in shots if url not in failure_shots]
    detail = ai_case_card(data)
    detail["steps"] = steps
    detail["screenshots"] = shots[:6]
    detail["expected"] = expected
    return detail


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND), **kwargs)

    def log_message(self, format, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/api/run":
            return self.send_json(run_status())
        if path == "/api/overview":
            return self.send_json(self.overview())
        if path == "/api/approvals":
            plan_id = (parse_qs(parsed.query).get("plan") or [""])[0]
            try:
                return self.send_json(waiting_approvals(plan_id))
            except ValueError as exc:
                return self.send_json({"error": str(exc)}, 400)
        if path == "/api/plans":
            return self.send_json(self.plans())
        if path.startswith("/api/plans/"):
            return self.plan_detail(path.removeprefix("/api/plans/"))
        if path == "/api/runs":
            kind = (parse_qs(parsed.query).get("kind") or ["script"])[0]
            if kind == "ai":
                return self.send_json([ai_run_summary(item) for item in ai_run_dirs()])
            return self.send_json([run_summary(item) | {"kind": "script"} for item in report_files()])
        if path.startswith("/api/runs/"):
            return self.run_detail(path.removeprefix("/api/runs/"), parse_qs(parsed.query))
        if path.startswith("/media/"):
            return self.media(path.removeprefix("/media/"))
        if path in {"/", "/index.html"}:
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > 4000:
            return self.send_json({"error": "The request is too large."}, 400)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return self.send_json({"error": "The request could not be read."}, 400)
        try:
            if path == "/api/run/start":
                plan_id = str(payload.get("plan") or "")
                mode = str(payload.get("mode") or "")
                plan = next((item for item in self.plans() if item["id"] == plan_id), None)
                if plan is None:
                    return self.send_json({"error": "Choose a test plan."}, 400)
                cases = plan_cases(next(item for item in PLANS.glob("*") if item.stem == plan_id))
                chosen = _selected_cases(cases, str(payload.get("cases") or ""))
                return self.send_json(start_run(mode, plan_id, chosen))
            if path == "/api/run/code":
                return self.send_json(submit_code(str(payload.get("code") or "")))
            if path == "/api/run/stop":
                return self.send_json(stop_run())
            if path == "/api/approvals":
                return self.send_json(approve_waiting(str(payload.get("plan") or "")))
        except ValueError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except OSError as exc:
            return self.send_json({"error": str(exc)}, 500)
        return self.send_json({"error": "Not found"}, 404)

    def overview(self) -> dict:
        runs = [run_summary(path) for path in report_files()[:8]]
        plans = self.plans()
        latest = runs[0] if runs else None
        return {
            "plans": len(plans),
            "runs": len(report_files()),
            "latest": latest,
            "recent": runs,
        }

    def plans(self) -> list[dict]:
        if not PLANS.is_dir():
            return []
        items = []
        for path in sorted(PLANS.iterdir()):
            if path.suffix.lower() not in {".txt", ".md", ".json"}:
                continue
            cases = plan_cases(path)
            items.append({
                "id": path.stem,
                "file": path.name,
                "title": plan_title(path),
                "cases": len(cases),
            })
        return items

    def plan_detail(self, plan_id: str):
        match = next((path for path in PLANS.glob("*") if path.stem == plan_id), None)
        if match is None or not match.is_file():
            return self.send_json({"error": "Plan not found"}, 404)
        text = redact(match.read_text(encoding="utf-8", errors="replace"))
        objective = ""
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if line.upper().startswith("OBJECTIVE:"):
                objective = line.split(":", 1)[1].strip()
                if not objective and index + 1 < len(lines):
                    objective = lines[index + 1].strip()
                break
        return self.send_json({
            "id": match.stem,
            "title": plan_title(match),
            "objective": objective,
            "cases": plan_case_details(match),
        })

    def run_detail(self, name: str, query: dict):
        kind = (query.get("kind") or ["script"])[0]
        case_id = (query.get("case") or [None])[0]
        if kind == "ai":
            return self.ai_detail(name, case_id)
        path = safe_under(OUTPUT / "reports", name)
        if path is None or path.suffix != ".json" or not path.name.startswith("playwright_"):
            return self.send_json({"error": "Run not found"}, 404)
        report = read_json(path)
        if case_id:
            detail = case_detail(report, case_id)
            if detail is None:
                return self.send_json({"error": "Test case not found"}, 404)
            detail["kind"] = "script"
            return self.send_json(detail)
        summary = run_summary(path)
        summary["kind"] = "script"
        summary["cases"] = [case_card(item) | {"kind": "script"} for item in report.get("results") or []]
        return self.send_json(summary)

    def ai_detail(self, name: str, case_id: str | None):
        if not RUN_ID.fullmatch(name or ""):
            return self.send_json({"error": "Run not found"}, 404)
        run_dir = (RUNS / name).resolve()
        try:
            run_dir.relative_to(RUNS.resolve())
        except ValueError:
            return self.send_json({"error": "Run not found"}, 404)
        if not run_dir.is_dir() or name.startswith("rec-"):
            return self.send_json({"error": "Run not found"}, 404)
        if case_id:
            detail = ai_case_detail(run_dir, case_id)
            if detail is None:
                return self.send_json({"error": "Test case not found"}, 404)
            return self.send_json(detail)
        summary = ai_run_summary(run_dir)
        summary["cases"] = [ai_case_card(data) for _, data in ai_executions(run_dir)]
        return self.send_json(summary)

    def media(self, relative: str):
        path = safe_under(OUTPUT, relative)
        if path is None or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            self.send_error(404)
            return
        data = path.read_bytes()
        kind = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        if path.suffix.lower() == ".webp":
            kind = "image/webp"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def _selected_cases(cases: list[dict], text: str) -> list[dict]:
    wanted = [part.strip() for part in re.split(r"[,;\s]+", text or "") if part.strip()]
    if not wanted:
        return cases
    by_id = {case["id"].upper(): case for case in cases}
    chosen = []
    seen = set()
    for case_id in wanted:
        match = by_id.get(case_id.upper())
        if match is None:
            raise ValueError(f"{case_id} is not a test case in this plan.")
        if match["id"] not in seen:
            chosen.append(match)
            seen.add(match["id"])
    return chosen


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Demo page: http://127.0.0.1:{PORT}")
    print("Open Run mode to start an AI run or a script run. Enter the verification code on the page or in this terminal.")
    print("Run logs are printed in this terminal.")
    print(f"Started {datetime.now():%Y-%m-%d %H:%M}")
    server.serve_forever()


if __name__ == "__main__":
    main()
