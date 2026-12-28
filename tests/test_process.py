"""Script process isolation still lets an operator type a verification code."""

import subprocess
import sys
from pathlib import Path

from regression_engine.execution.process import child_stdin, run_isolated, terminal_is_interactive


def test_child_stdin_stays_attached_for_a_terminal(monkeypatch):
    class Terminal:
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Terminal())
    assert child_stdin() is None


def test_child_stdin_is_closed_when_there_is_no_terminal(monkeypatch):
    class Pipe:
        def isatty(self):
            return False

    monkeypatch.setattr(sys, "stdin", Pipe())
    assert child_stdin() is subprocess.DEVNULL


def test_run_isolated_writes_the_prompt_to_the_log(tmp_path, monkeypatch):
    script = tmp_path / "prompt.py"
    script.write_text(
        "print('Verification code: ', end='', flush=True)\nprint('waiting', flush=True)\n",
        encoding="utf-8",
    )
    log_file = tmp_path / "execution.log"
    monkeypatch.setattr("regression_engine.execution.process.terminal_is_interactive", lambda: False)

    outcome = run_isolated([sys.executable, str(script)], {}, tmp_path, log_file, 30)

    assert outcome.exit_code == 0 and not outcome.timed_out
    log = log_file.read_text(encoding="utf-8")
    assert "Verification code:" in log and "waiting" in log


def test_interactive_run_marks_the_child_environment(tmp_path, monkeypatch):
    script = tmp_path / "env.py"
    script.write_text("import os; print(os.environ.get('ZTR_INTERACTIVE', ''), flush=True)\n", encoding="utf-8")
    log_file = tmp_path / "execution.log"
    monkeypatch.setattr("regression_engine.execution.process.terminal_is_interactive", lambda: True)
    monkeypatch.setattr("regression_engine.execution.process.child_stdin", lambda: subprocess.DEVNULL)

    outcome = run_isolated([sys.executable, str(script)], {}, tmp_path, log_file, 30)

    assert outcome.exit_code == 0
    assert log_file.read_text(encoding="utf-8").strip() == "1"


def test_terminal_detection_uses_the_parent_streams(monkeypatch):
    class Terminal:
        def isatty(self):
            return True

    class Pipe:
        def isatty(self):
            return False

    monkeypatch.setattr(sys, "stdin", Pipe())
    monkeypatch.setattr(sys, "stdout", Terminal())
    assert terminal_is_interactive()
