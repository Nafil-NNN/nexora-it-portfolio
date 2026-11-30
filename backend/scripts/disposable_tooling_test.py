"""Test the tooling on a throwaway PostgreSQL server. The installed server is not used.

Run from the backend folder:
    .venv\\Scripts\\python scripts\\disposable_tooling_test.py

Needs the PostgreSQL 18 programs (set PG_BIN if they are elsewhere), Node and the Playwright
browser. Ports 8000 and 5173 must be free. It asks for nothing: the server, its roles and
their random passwords exist only while it runs.
"""

import sys
import time
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BACKEND), str(Path(__file__).resolve().parent)]

import pytest  # noqa: E402
from db_foundation_test import Recorder, tested_code  # noqa: E402

from test_support import audit_temp  # noqa: E402
from tooling_tests import cluster  # noqa: E402

RESULTS = BACKEND / "tooling-test.log"  # ignored by Git


def main(arguments: list[str]) -> int:
    code_state = tested_code()
    recorder = Recorder()
    folders_before = audit_temp.nexora_folders()
    started = time.monotonic()
    with cluster.running() as server:
        cluster.current = server
        print(f"throwaway server on {cluster.HOST}:{server.port}")
        code = pytest.main(
            ["-q", "--tb=short", "-p", "no:cacheprovider", "--rootdir", str(BACKEND),
             "-c", str(BACKEND / "pyproject.toml"),
             *(arguments or [str(BACKEND / "tooling_tests")])],
            plugins=[recorder],
        )
    took = f"duration: {time.monotonic() - started:.1f} s"
    left = len(audit_temp.nexora_folders() - folders_before)
    if left and not code:
        code = 1
    outcomes = list(recorder.outcomes.values())
    counts = ", ".join(f"{name} {outcomes.count(name)}" for name in ("PASS", "FAIL", "ERROR", "SKIP"))
    lines = [
        f"tooling tests on a throwaway server, {datetime.now().astimezone():%Y-%m-%d %H:%M %z}",
        f"exit code {int(code)}: {counts}",
        *code_state,
        took,
        f"temporary folders left by this run: {left}",
        *(f"{outcome} {name}" for name, outcome in recorder.outcomes.items()),
        *recorder.details,
        *recorder.timings(),
    ]
    RESULTS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[1:6]))
    print(f"Results written to {RESULTS.name}")
    return int(code)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main(sys.argv[1:]))
