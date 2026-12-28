"""Running one generated script with the pytest test runner in its own process.

Each test case gets a separate process (and therefore a fresh browser), a
private pytest configuration (so project settings, plugins and conftest
files do not change how a script runs), a time limit after which the whole
process tree, browser included, is killed, and a log file with everything
the process printed.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

PYTEST_EXIT_CODES = {
    0: "all tests passed",
    1: "tests failed",
    2: "interrupted",
    3: "internal pytest error",
    4: "pytest usage error",
    5: "no tests collected",
}
PYTEST_INI = "[pytest]\n# Written by the Zero Touch Regression Engine for one script execution.\npython_classes =\n"


@dataclass
class ProcessOutcome:
    command: list[str]
    exit_code: int | None
    timed_out: bool
    duration_ms: int

    @property
    def exit_meaning(self) -> str:
        if self.timed_out:
            return "killed after the time limit"
        return PYTEST_EXIT_CODES.get(self.exit_code, f"exit code {self.exit_code}")


def pytest_command(script: Path, ini: Path, junit: Path) -> list[str]:
    return [
        sys.executable, "-m", "pytest", str(script),
        "-c", str(ini), "--rootdir", str(ini.parent), "--confcutdir", str(script.parent),
        "--import-mode=importlib", "-p", "no:cacheprovider",
        "-s", "-q", "--tb=short", "-o", "junit_family=xunit2", "--junitxml", str(junit),
    ]


def terminal_is_interactive() -> bool:
    """True when an operator can type a verification code in this process."""
    for stream in (sys.stdin, sys.stdout):
        try:
            if stream is not None and stream.isatty():
                return True
        except Exception:
            continue
    return False


def child_stdin():
    """Keep the operator terminal attached so a generated script can wait for a code."""
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            return None
    except Exception:
        pass
    return subprocess.DEVNULL


def run_isolated(command: list[str], env: dict[str, str], cwd: Path, log_file: Path, timeout_s: int) -> ProcessOutcome:
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    started = time.monotonic()
    timed_out = False
    interactive = terminal_is_interactive()
    child_env = {**env, "PYTHONUNBUFFERED": "1"}
    if interactive:
        child_env["ZTR_INTERACTIVE"] = "1"
    echo = interactive
    with open(log_file, "w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command, cwd=cwd, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=child_stdin(), text=True, encoding="utf-8", errors="replace", bufsize=1, **flags,
        )
        pump = threading.Thread(target=_copy_output, args=(process, log, echo), daemon=True)
        pump.start()
        try:
            exit_code = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out, exit_code = True, None
            _kill_tree(process)
        except BaseException:
            _kill_tree(process)
            raise
        finally:
            pump.join(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
    return ProcessOutcome(command, exit_code, timed_out, int((time.monotonic() - started) * 1000))


def _copy_output(process: subprocess.Popen, log, echo: bool) -> None:
    stream = process.stdout
    if stream is None:
        return
    for chunk in iter(stream.readline, ""):
        log.write(chunk)
        log.flush()
        if echo:
            sys.stdout.write(chunk)
            sys.stdout.flush()


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
