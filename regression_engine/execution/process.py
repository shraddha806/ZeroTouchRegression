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


def run_isolated(command: list[str], env: dict[str, str], cwd: Path, log_file: Path, timeout_s: int) -> ProcessOutcome:
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    started = time.monotonic()
    timed_out = False
    with open(log_file, "w", encoding="utf-8") as log:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, **flags)
        try:
            exit_code = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out, exit_code = True, None
            _kill_tree(process)
        except BaseException:
            _kill_tree(process)
            raise
    return ProcessOutcome(command, exit_code, timed_out, int((time.monotonic() - started) * 1000))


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
