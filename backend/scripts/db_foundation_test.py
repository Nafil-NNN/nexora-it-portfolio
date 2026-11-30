"""Database tests on nexora_test: migrations, constraints, privileges, authentication, users and tickets.

THIS CHANGES nexora_test: it removes and re-applies the tables, adds synthetic accounts and
empties the tables again. For a moment it grants the test application role extra privileges
and creates an extra table, schema and function, then removes them all. It stops first if the database holds any row or any unexpected table.
Other databases are not changed; two refused connection attempts to nexora_dev are part of the test.
It takes about seven minutes. Let it finish: stopping it part way can leave synthetic rows behind.

You are asked for two passwords at hidden prompts. They stay in memory and are never written.
Run it yourself in a terminal, from the backend folder:
    .venv\\Scripts\\python scripts\\db_foundation_test.py
"""

import os
import subprocess
import sys
import time
from datetime import datetime
from getpass import getpass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BACKEND), str(Path(__file__).resolve().parent)]

import pytest  # noqa: E402
from db_smoke import has_console  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

from db_tests import target  # noqa: E402
from test_support import audit_temp  # noqa: E402

RESULTS = BACKEND / "db-foundation-test.log"  # ignored by Git


class Recorder:
    """Collect one line per test for the result file."""

    def __init__(self) -> None:
        self.outcomes: dict[str, str] = {}
        self.details: list[str] = []
        self.seconds: dict[str, float] = {}  # setup, test and teardown together
        self.file_started: dict[str, str] = {}  # clock time, to compare with the server log

    def pytest_runtest_logstart(self, nodeid, location) -> None:
        self.file_started.setdefault(nodeid.split("::")[0], f"{datetime.now():%H:%M:%S}")

    def timings(self) -> list[str]:
        per_file: dict[str, float] = {}
        for name, taken in self.seconds.items():
            file = name.split("::")[0]
            per_file[file] = per_file.get(file, 0.0) + taken
        return [
            *(f"FILE {per_file[f]:7.1f} s, started {self.file_started.get(f, '?')}  {f}" for f in per_file),
            *(f"TIME {taken:7.2f} s  {name}" for name, taken in self.seconds.items()),
        ]

    def pytest_runtest_logreport(self, report) -> None:
        self.seconds[report.nodeid] = self.seconds.get(report.nodeid, 0.0) + report.duration
        if report.failed:
            self.outcomes[report.nodeid] = "FAIL" if report.when == "call" else "ERROR"
            crash = getattr(report.longrepr, "reprcrash", None)
            message = crash.message if crash else str(report.longrepr)
            self.details.append(f"--- {report.nodeid}\n{message[:600]}")
        elif report.skipped:
            self.outcomes[report.nodeid] = "SKIP"
        elif report.when == "call":
            self.outcomes.setdefault(report.nodeid, "PASS")


def ask(role: str) -> target.Secret | None:
    for attempt in range(1, 4):
        secret = target.Secret(getpass(f"Password for {role} (attempt {attempt} of 3): "))
        probe = target.Target(owner_password=secret, app_password=secret)
        engine = probe.engine(role)
        try:
            with engine.connect():
                return secret
        except OperationalError as error:
            message = " ".join(str(error.orig).split())
            if "password authentication failed" not in message:
                print(message)
                return None
            print("Wrong password.")
        finally:
            engine.dispose()
    return None


def tested_code() -> list[str]:
    """The commit being tested and whether the working tree differs from it."""

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=BACKEND, capture_output=True, text=True, check=True, timeout=30
        ).stdout.strip()

    try:
        changed = git("status", "--porcelain").splitlines()
        state = "clean" if not changed else f"NOT CLEAN, {len(changed)} changed or untracked files"
        return [f"commit: {git('rev-parse', 'HEAD')}", f"working tree: {state}"]
    except (OSError, subprocess.SubprocessError):
        return ["commit: unknown (git not available)", "working tree: unknown"]


def run(connection_target: target.Target, results: Path = RESULTS) -> int:
    target.current = connection_target
    code_state = tested_code()  # read before the tests run
    os.environ.pop("PYTEST_ADDOPTS", None)  # no extra options such as showing local values
    recorder = Recorder()
    folders_before = audit_temp.nexora_folders()
    started = time.monotonic()
    code = pytest.main(
        ["-q", "--tb=short", "-p", "no:cacheprovider", "--rootdir", str(BACKEND),
         "-c", str(BACKEND / "pyproject.toml"), str(BACKEND / "db_tests")],
        plugins=[recorder],
    )
    took = f"duration: {time.monotonic() - started:.1f} s"
    # The session has ended, so the tests' temporary folders must be gone.
    left = len(audit_temp.nexora_folders() - folders_before)
    cleanup = f"temporary folders left by this run: {left}"
    if left and not code:
        code = 1
    outcomes = list(recorder.outcomes.values())
    counts = ", ".join(f"{name} {outcomes.count(name)}" for name in ("PASS", "FAIL", "ERROR", "SKIP"))
    lines = [
        f"nexora_test database tests, {datetime.now().astimezone():%Y-%m-%d %H:%M %z}",
        f"exit code {int(code)}: {counts}",
        *code_state,
        took,
        cleanup,
        *(f"{outcome} {name}" for name, outcome in recorder.outcomes.items()),
        *recorder.details,
        *recorder.timings(),
    ]
    results.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{lines[1]}")
    print("\n".join(code_state))
    print(took)
    print(cleanup)
    print(f"Results written to {results.name}")
    return int(code)


def main() -> int:
    if not has_console():
        print("Run this in an interactive terminal so the password prompts stay hidden.")
        return 2
    print(__doc__.split("Run it yourself")[0])
    owner = ask(target.OWNER_ROLE)
    app = ask(target.APP_ROLE) if owner else None
    if not app:
        print("Stopped. Nothing was changed.")
        return 2
    return run(target.Target(owner_password=owner, app_password=app))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
