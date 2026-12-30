"""Start an existing pipeline command and describe its progress for the demo page.

The pipeline itself is not changed. This module only starts the same commands
a person would type, then reads the saved run files.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "output"
STATE_DIR = Path(__file__).resolve().parent / ".demo-run"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
STEP_LINE = re.compile(r"^\s*\[(PASSED|FAILED|ERROR|SKIPPED)\s*\]\s+(\S+)\s+(.*)$")
RUN_LINE = re.compile(r"^Run\s+(\S+)")
WAIT_TEXT = "waiting for a verification code"
CODE = re.compile(r"^[A-Za-z0-9]{4,10}$")

_lock = threading.Lock()
_run: dict | None = None
_orphan_checked_at = 0.0
STATE_FILE = STATE_DIR / "current.json"


class _AttachedProcess:
    """A run that was started earlier and is still alive after the demo server restarted."""

    def __init__(self, pid: int):
        self.pid = pid
        self.returncode = None

    def poll(self):
        if _alive(self.pid):
            return None
        if self.returncode is None:
            self.returncode = 1
        return self.returncode

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while self.poll() is None:
            if deadline is not None and time.time() >= deadline:
                raise subprocess.TimeoutExpired(cmd=str(self.pid), timeout=timeout)
            time.sleep(0.2)
        return self.returncode

    def kill(self):
        _kill_pid(self.pid)


def _python() -> str:
    return str(PYTHON if PYTHON.is_file() else Path(sys.executable))


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _tail(path: Path, limit: int = 80_000) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return data[-limit:].decode("utf-8", errors="replace")


def _media(path: Path) -> str | None:
    try:
        relative = path.resolve().relative_to(OUTPUT.resolve())
    except ValueError:
        return None
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} or not path.is_file():
        return None
    return "/media/" + relative.as_posix()


def _latest_shot(folder: Path) -> str | None:
    if not folder.is_dir():
        return None
    shots = [path for path in folder.rglob("*") if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}]
    if not shots:
        return None
    newest = max(shots, key=lambda path: path.stat().st_mtime)
    return _media(newest)


def _first_line(text: str | None) -> str:
    line = (text or "").strip().splitlines()
    return line[0] if line else ""


class _KeyEvent(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", wintypes.BOOL),
        ("wRepeatCount", wintypes.WORD),
        ("wVirtualKeyCode", wintypes.WORD),
        ("wVirtualScanCode", wintypes.WORD),
        ("UnicodeChar", wintypes.WCHAR),
        ("dwControlKeyState", wintypes.DWORD),
    ]


class _InputRecord(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("KeyEvent", _KeyEvent)]


def _write_console_line(pid: int, text: str) -> None:
    if os.name != "nt":
        raise OSError("Verification from this page is set up for Windows.")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        raise OSError("The run is not ready for the verification code yet.")
    try:
        handle = kernel32.CreateFileW(
            "CONIN$",
            0x80000000 | 0x40000000,
            0x00000001 | 0x00000002,
            None,
            3,
            0,
            None,
        )
        if not handle or handle == wintypes.HANDLE(-1).value:
            raise OSError("The verification code could not be sent.")
        records = []
        for char in text + "\r":
            for down in (True, False):
                record = _InputRecord()
                record.EventType = 1
                record.KeyEvent.bKeyDown = down
                record.KeyEvent.wRepeatCount = 1
                record.KeyEvent.wVirtualKeyCode = 0x0D if char == "\r" else 0
                record.KeyEvent.UnicodeChar = char
                records.append(record)
        array = (_InputRecord * len(records))(*records)
        written = wintypes.DWORD()
        try:
            if not kernel32.WriteConsoleInputW(handle, array, len(records), ctypes.byref(written)):
                raise OSError("The verification code could not be sent.")
        finally:
            kernel32.CloseHandle(handle)
    finally:
        kernel32.FreeConsole()


def _send_console_line(pid: int, text: str) -> None:
    # Attach in a helper process so the demo server stays connected to this terminal.
    result = subprocess.run(
        [_python(), str(Path(__file__).resolve()), "--send-code", str(pid), text],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        raise OSError("The verification code could not be sent.")


def _browser_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    installed = Path.home() / "AppData" / "Local" / "ms-playwright"
    current = env.get("PLAYWRIGHT_BROWSERS_PATH", "")
    current_ok = bool(current) and Path(current).is_dir() and "cursor-sandbox-cache" not in current
    if installed.is_dir() and not current_ok:
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(installed)
    return env


def _process_parents() -> dict[int, int]:
    if os.name != "nt":
        return {}
    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return {}
    parents = {}
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return {}
        while True:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return parents


def _descendants(pid: int) -> list[int]:
    parents = _process_parents()
    children: dict[int, list[int]] = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)
    found = []
    stack = list(children.get(pid, []))
    while stack:
        child = stack.pop()
        if child in found or child == pid:
            continue
        found.append(child)
        stack.extend(children.get(child, []))
    return found


def _remember_tree(current: dict) -> None:
    pid = current["process"].pid
    seen = set(current.get("seen_pids") or [])
    seen.add(pid)
    seen.update(_descendants(pid))
    current["seen_pids"] = seen


def _alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    return pid in _process_parents()


def _created_at(pid: int) -> float | None:
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    created = wintypes.FILETIME()
    exited = wintypes.FILETIME()
    kernel = wintypes.FILETIME()
    user = wintypes.FILETIME()
    try:
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
    finally:
        kernel32.CloseHandle(handle)
    ticks = (int(created.dwHighDateTime) << 32) + int(created.dwLowDateTime)
    return ticks / 10_000_000 - 11644473600


def _belongs_to_run(pid: int, current: dict) -> bool:
    if not _alive(pid):
        return False
    if pid == current["process"].pid or pid in _descendants(current["process"].pid):
        return True
    created = _created_at(pid)
    return created is not None and created >= float(current["started"]) - 2


def _run_active(current: dict) -> bool:
    if current["process"].poll() is None:
        return True
    if current.get("stopped"):
        return False
    return any(_belongs_to_run(pid, current) for pid in current.get("seen_pids") or [] if pid != current["process"].pid)


def _kill_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            return


def _follow_log(path: Path, process: subprocess.Popen, label: str) -> None:
    print(label, flush=True)
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            while True:
                line = handle.readline()
                if line:
                    print(line, end="", flush=True)
                    continue
                if process.poll() is not None:
                    rest = handle.read()
                    if rest:
                        print(rest, end="", flush=True)
                    break
                time.sleep(0.2)
    except OSError as exc:
        print(f"The run log could not be read: {exc}", flush=True)
    code = process.poll()
    print(f"Run process ended with exit code {code}.", flush=True)


def _watch_terminal_code(process: subprocess.Popen) -> None:
    if os.name != "nt" or sys.stdin is None or not sys.stdin.isatty():
        return
    import msvcrt

    typed = []
    while process.poll() is None:
        try:
            waiting = bool(status().get("needs_code"))
        except Exception:
            waiting = False
        if not waiting:
            typed.clear()
            time.sleep(0.2)
            continue
        if not msvcrt.kbhit():
            time.sleep(0.05)
            continue
        char = msvcrt.getwch()
        if char in {"\r", "\n"}:
            print(flush=True)
            code = "".join(typed).strip()
            typed.clear()
            if not code:
                continue
            try:
                submit_code(code)
                print("Verification code sent from this terminal. The run will continue if the code is accepted.", flush=True)
            except ValueError as exc:
                print(str(exc), flush=True)
            continue
        if char == "\b":
            if typed:
                typed.pop()
                print("\b \b", end="", flush=True)
            continue
        if char.isprintable():
            typed.append(char)
            print(char, end="", flush=True)


def _save_state(current: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": current["process"].pid,
        "mode": current["mode"],
        "plan_id": current["plan_id"],
        "cases": current["cases"],
        "started": current["started"],
    }
    STATE_FILE.write_text(json.dumps(payload), encoding="utf-8")


def _demo_commands() -> list[tuple[int, str]]:
    if os.name != "nt":
        return []
    script = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -and $_.CommandLine -like '*main.py*' -and $_.CommandLine -like '*current.log*' } | "
        "ForEach-Object { '{0}|||{1}' -f $_.ProcessId, $_.CommandLine }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in result.stdout.splitlines():
        if "|||" not in line:
            continue
        pid_text, command = line.split("|||", 1)
        if pid_text.isdigit() and "main.py" in command and "current.log" in command and "Get-CimInstance" not in command:
            rows.append((int(pid_text), command))
    return rows


def _cases_from_command(plan_id: str, command: str) -> list[dict]:
    ids = re.findall(r"--case\s+([A-Za-z0-9._-]+)", command)
    if ids:
        return [{"id": case_id, "name": case_id} for case_id in ids]
    return [{"id": plan_id, "name": plan_id}]


def _attach(pid: int, mode: str, plan_id: str, cases: list[dict], started: float) -> None:
    global _run
    log_path = STATE_DIR / "current.log"
    process = _AttachedProcess(pid)
    _run = {
        "mode": mode,
        "plan_id": plan_id,
        "cases": cases,
        "process": process,
        "log_path": log_path,
        "started": started,
        "code_sent_at": 0.0,
        "stopped": False,
        "seen_pids": {pid},
    }
    _remember_tree(_run)
    threading.Thread(
        target=_follow_log,
        args=(log_path, process, f"Reconnected to the {plan_id} run that was already in progress."),
        daemon=True,
    ).start()
    threading.Thread(target=_watch_terminal_code, args=(process,), daemon=True).start()


def _reattach() -> None:
    global _orphan_checked_at
    with _lock:
        if _run is not None:
            return
        if time.time() - _orphan_checked_at < 3:
            return
        _orphan_checked_at = time.time()
    saved = _read_json(STATE_FILE) if STATE_FILE.is_file() else None
    if isinstance(saved, dict):
        try:
            pid = int(saved.get("pid"))
        except (TypeError, ValueError):
            pid = 0
        if pid and _alive(pid) and saved.get("mode") in {"ai", "script"} and saved.get("plan_id"):
            cases = saved.get("cases") if isinstance(saved.get("cases"), list) else []
            if _run is None:
                _attach(pid, saved["mode"], str(saved["plan_id"]), cases, float(saved.get("started") or time.time()))
            return
    for pid, command in _demo_commands():
        match = re.search(r"main\.py\s+(execute|run-scripts)\s+(\S+)", command)
        if not match or not _alive(pid):
            continue
        mode = "ai" if match.group(1) == "execute" else "script"
        plan_id = match.group(2)
        started = _created_at(pid) or time.time()
        if _run is None:
            _attach(pid, mode, plan_id, _cases_from_command(plan_id, command), started)
        return


def start_run(mode: str, plan_id: str, cases: list[dict]) -> dict:
    global _run
    if mode not in {"ai", "script"}:
        raise ValueError("Choose AI run or script run.")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", plan_id or ""):
        raise ValueError("Choose a test plan.")
    for case in cases:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", str(case.get("id") or "")):
            raise ValueError("A test case ID is not valid.")
    _reattach()
    with _lock:
        if _run and _run_active(_run):
            raise ValueError("A run is already in progress. Stop it before starting another.")
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        log_path = STATE_DIR / "current.log"
        try:
            log_path.write_text("", encoding="utf-8")
        except OSError as exc:
            raise ValueError("A previous run is still using the demo log. Stop that run, then start again.") from exc
        action = "execute" if mode == "ai" else "run-scripts"
        case_flags = "".join(f" --case {case['id']}" for case in cases)
        # A hidden console keeps input available for the verification code.
        # Output is saved and also copied to the server terminal.
        command = f'"{_python()}" main.py {action} {plan_id} --headed{case_flags} > "{log_path}" 2>&1'
        startup = None
        flags = 0
        if os.name == "nt":
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            flags = subprocess.CREATE_NEW_CONSOLE
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            shell=True,
            env=_browser_env(),
            startupinfo=startup,
            creationflags=flags,
        )
        ids = ", ".join(case["id"] for case in cases)
        kind = "AI run" if mode == "ai" else "Script run"
        _run = {
            "mode": mode,
            "plan_id": plan_id,
            "cases": cases,
            "process": process,
            "log_path": log_path,
            "started": time.time(),
            "code_sent_at": 0.0,
            "stopped": False,
            "seen_pids": {process.pid},
        }
        _remember_tree(_run)
        _save_state(_run)
        threading.Thread(
            target=_follow_log,
            args=(log_path, process, f"Starting {kind} for {plan_id}: {ids}"),
            daemon=True,
        ).start()
        threading.Thread(target=_watch_terminal_code, args=(process,), daemon=True).start()
    return status()


def stop_run() -> dict:
    _reattach()
    with _lock:
        current = _run
        if current is None:
            missing = True
        else:
            missing = False
            if not _run_active(current) and not current.get("stopped"):
                already_done = True
            else:
                already_done = False
                current["stopped"] = True
                _remember_tree(current)
                targets = set(current.get("seen_pids") or [])
                targets.add(current["process"].pid)
    if missing:
        state = status()
        state["message"] = "There is no run in progress."
        return state
    if already_done:
        return status()
    print("Stopping the run.", flush=True)
    for pid in sorted(targets, reverse=True):
        if _belongs_to_run(pid, current):
            _kill_pid(pid)
    _kill_pid(current["process"].pid)
    try:
        current["process"].wait(timeout=8)
    except subprocess.TimeoutExpired:
        current["process"].kill()
    for pid in list(targets) + _descendants(current["process"].pid):
        if _belongs_to_run(pid, current):
            _kill_pid(pid)
    print("The run was stopped.", flush=True)
    return status()


def submit_code(code: str) -> dict:
    cleaned = (code or "").strip()
    if not CODE.fullmatch(cleaned):
        raise ValueError("Enter only the verification code, with no spaces.")
    _reattach()
    with _lock:
        current = _run
    if not current or current["process"].poll() is not None:
        raise ValueError("No run is waiting for a verification code.")
    if not status().get("needs_code"):
        raise ValueError("The run is not waiting for a verification code.")
    _send_console_line(current["process"].pid, cleaned)
    current["code_sent_at"] = time.time()
    print("Verification code sent. The run will continue if the code is accepted.", flush=True)
    return status()


def _run_id(log_text: str, mode: str, started: float) -> str | None:
    for line in log_text.splitlines():
        match = RUN_LINE.match(line.strip())
        if match:
            return match.group(1)
    folder = OUTPUT / ("runs" if mode == "ai" else "script_runs")
    if not folder.is_dir():
        return None
    recent = [path for path in folder.iterdir() if path.is_dir() and path.stat().st_mtime >= started - 2]
    if not recent:
        return None
    return max(recent, key=lambda path: path.stat().st_mtime).name


def _needs_code(log_text: str, sent_at: float) -> bool:
    lowered = log_text.lower()
    last_wait = lowered.rfind(WAIT_TEXT)
    if last_wait < 0:
        return False
    after = lowered[last_wait:]
    if "verification code accepted" in after or "no verification code was entered" in after:
        return False
    if sent_at and time.time() - sent_at < 8:
        return False
    return True


def _script_for(plan_id: str, case_id: str, started: float) -> str | None:
    folder = OUTPUT / "generated_scripts" / plan_id / case_id
    if not folder.is_dir():
        return None
    scripts = [path for path in folder.glob("test_*.py") if path.stat().st_mtime >= started - 2]
    if not scripts:
        return None
    newest = max(scripts, key=lambda path: path.stat().st_mtime)
    return newest.name


def _ai_cases(run_id: str | None, plan_cases: list[dict], started: float, plan_id: str) -> list[dict]:
    rows = []
    for case in plan_cases:
        item = {
            "id": case["id"],
            "name": case["name"],
            "status": "WAITING",
            "step": "Waiting to start",
            "script": None,
            "screenshot": None,
        }
        if run_id:
            execution = OUTPUT / "runs" / run_id / case["id"] / "execution.json"
            data = _read_json(execution) if execution.is_file() else None
            if data:
                item["status"] = str(data.get("status") or "running").upper()
                steps = list(data.get("setup_step_results") or []) + list(data.get("step_results") or [])
                active = next((step for step in reversed(steps) if str(step.get("status") or "").lower() in {"running", "failed", "error"}), None)
                if active is None and steps:
                    active = steps[-1]
                if active:
                    item["step"] = _first_line(active.get("description")) or active.get("step_id")
                item["screenshot"] = _latest_shot(execution.parent / "screenshots")
                if item["status"] == "PASSED":
                    item["script"] = _script_for(plan_id, case["id"], started)
        rows.append(item)
    return rows


def running_hint(run_id: str, plan_id: str, case_id: str) -> bool:
    folder = OUTPUT / "script_runs" / run_id / plan_id / case_id
    return folder.is_dir()


def _blocked_reason(run_id: str, plan_id: str, case_id: str) -> str:
    report = OUTPUT / "reports" / f"playwright_{run_id}_{plan_id}.json"
    data = _read_json(report) if report.is_file() else None
    if not data:
        return ""
    item = next((row for row in data.get("results") or [] if row.get("test_case_id") == case_id), None)
    if not item or str(item.get("status") or "").upper() != "BLOCKED":
        return ""
    reason = str(item.get("reason") or "")
    if "awaiting approval" in reason:
        return "This script is waiting for approval, so it was not run."
    return "This case was not run."


def _script_cases(run_id: str | None, plan_id: str, plan_cases: list[dict]) -> list[dict]:
    rows = []
    for case in plan_cases:
        item = {
            "id": case["id"],
            "name": case["name"],
            "status": "WAITING",
            "step": "Waiting to start",
            "script": None,
            "screenshot": None,
        }
        if run_id:
            folder = OUTPUT / "script_runs" / run_id / plan_id / case["id"]
            result = _read_json(folder / "result.json") if (folder / "result.json").is_file() else None
            if result is None and (folder / "failure.json").is_file():
                result = _read_json(folder / "failure.json")
            log_text = _tail(folder / "execution.log") if (folder / "execution.log").is_file() else ""
            printed = []
            for line in log_text.splitlines():
                match = STEP_LINE.match(line)
                if match:
                    printed.append(match)
            if result:
                item["status"] = str(result.get("status") or "error").upper()
                steps = result.get("steps") or []
                failed = next((step for step in steps if str(step.get("status") or "").lower() in {"failed", "error"}), None)
                chosen = failed or (steps[-1] if steps else None)
                if chosen:
                    item["step"] = _first_line(chosen.get("description")) or chosen.get("step_id")
                elif result.get("reason"):
                    item["step"] = _first_line(str(result.get("reason")))
            elif folder.is_dir():
                item["status"] = "RUNNING"
                if printed:
                    last = printed[-1]
                    item["step"] = _first_line(last.group(3)) or last.group(2)
                else:
                    item["step"] = "Opening the application"
            elif not running_hint(run_id, plan_id, case["id"]):
                blocked = _blocked_reason(run_id, plan_id, case["id"])
                if blocked:
                    item["status"] = "BLOCKED"
                    item["step"] = blocked
            item["screenshot"] = _latest_shot(folder)
        rows.append(item)
    return rows


def _stages(mode: str, cases: list[dict], finished: bool, needs_code: bool) -> list[dict]:
    started = any(case["status"] != "WAITING" for case in cases)
    checking = any(case["status"] in {"RUNNING", "PASSED", "FAILED", "ERROR"} for case in cases)
    scripts = any(case.get("script") for case in cases)
    if mode == "ai":
        labels = [
            ("Read the plan", True),
            ("Sign in", started or needs_code),
            ("AI performs the cases", checking),
            ("Save a script for each passed case", scripts or finished),
            ("Show the result", finished),
        ]
    else:
        labels = [
            ("Read the plan", True),
            ("Sign in", started or needs_code),
            ("Repeat each case with the saved script", checking),
            ("Check the expected results", finished or any(case["status"] in {"PASSED", "FAILED", "ERROR"} for case in cases)),
            ("Show the result", finished),
        ]
    stages = []
    active_set = False
    for title, done in labels:
        if finished:
            state = "done"
        elif done and not active_set and title != labels[-1][0]:
            # Mark the latest reached stage as current until the run finishes.
            state = "done"
        elif not done and not active_set:
            state = "current"
            active_set = True
        else:
            state = "done" if done else "waiting"
        stages.append({"title": title, "state": state})
    if not finished and not active_set and stages:
        stages[-1]["state"] = "current"
    if needs_code:
        for stage in stages:
            if stage["title"] == "Sign in":
                stage["state"] = "current"
    return stages


def status() -> dict:
    _reattach()
    with _lock:
        current = _run
    if current is None:
        return {"running": False, "finished": False, "needs_code": False, "cases": [], "stages": []}
    process = current["process"]
    if process.poll() is None:
        _remember_tree(current)
    running = _run_active(current)
    log_text = _tail(current["log_path"])
    run_id = _run_id(log_text, current["mode"], current["started"])
    needs_code = running and _needs_code(log_text, current.get("code_sent_at") or 0)
    if current["mode"] == "ai":
        cases = _ai_cases(run_id, current["cases"], current["started"], current["plan_id"])
    else:
        cases = _script_cases(run_id, current["plan_id"], current["cases"])
    finished = not running
    stopped = bool(current.get("stopped"))
    if finished:
        for case in cases:
            if case["status"] == "RUNNING":
                case["status"] = "STOPPED" if stopped else "ERROR"
                case["step"] = "Stopped before this case finished." if stopped else "This case did not finish."
            elif stopped and case["status"] == "WAITING":
                case["status"] = "NOT_RUN"
                case["step"] = "Not started because the run was stopped."
    if needs_code:
        message = "The application is waiting for a verification code. Enter it here, or in the terminal."
    elif not run_id and not finished:
        message = "Starting the run and opening the application."
    elif finished and stopped:
        message = "This run was stopped."
    elif finished:
        passed = sum(1 for case in cases if case["status"] == "PASSED")
        if cases and passed == len(cases):
            if current["mode"] == "ai":
                message = "This run is completed. Next step: choose Script run, keep the same test cases, and start."
            else:
                message = "This run is completed. Next step: open Latest results and review the script run."
        else:
            message = (
                f"This run is completed. {passed} of {len(cases)} cases passed. "
                "Next step: open Latest results to see what needs attention."
            )
    else:
        active = next((case for case in cases if case["status"] == "RUNNING"), None)
        if active:
            message = f"{active['id']} is running. {active['step']}"
        else:
            message = "The run is in progress."
    shot = next((case["screenshot"] for case in reversed(cases) if case.get("screenshot")), None)
    return {
        "running": running,
        "finished": finished,
        "needs_code": needs_code,
        "mode": current["mode"],
        "plan_id": current["plan_id"],
        "run_id": run_id,
        "message": message,
        "cases": cases,
        "stages": _stages(current["mode"], cases, finished, needs_code),
        "screenshot": shot,
        "exit_code": None if running else process.returncode,
    }


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--send-code":
    try:
        _write_console_line(int(sys.argv[2]), sys.argv[3])
    except OSError:
        sys.exit(1)
