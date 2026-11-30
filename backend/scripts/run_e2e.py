"""Browser tests with synthetic data on nexora_e2e.

Run it yourself in a terminal, from the backend folder:
    $env:APP_ENV = 'test'; .venv\\Scripts\\python scripts\\run_e2e.py

nexora_e2e must be prepared and empty. THIS ADDS synthetic data to it, and the data stays.
There is no reset, so a second run on the same database is refused. No other database is
touched.

You are asked for the two nexora_e2e role passwords at hidden prompts. Ports 8000 and 5173
must be free. The browser tests without data need none of this: npm run test:e2e in tests/.

Exit codes: 0 passed; 1 refused, failed or interrupted with nothing committed; 2 not started;
3 failed or cut short after nexora_e2e had changed; 4 the commit was not confirmed.
"""

import argparse
import os
import sys
from getpass import getpass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.cli import has_console  # noqa: E402
from app.db.guard import GuardError  # noqa: E402
from app.seed import Commit, CommitUncertain, SeedRefused  # noqa: E402
from tooling import e2e, preparation  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(prog="run_e2e.py").parse_args(argv)
    if os.environ.get("APP_ENV") != "test":
        print("Set APP_ENV to test in this shell.")
        return 2
    if not has_console():
        print("Run this in an interactive terminal so the password prompts stay hidden.")
        return 2
    commit = Commit()
    try:
        return _command(commit)
    except BaseException as error:  # whatever happened, say how far the commit got
        return _report(error, commit)


def _command(commit: Commit) -> int:
    target = preparation.TARGETS["e2e"]
    owner = getpass(f"Password for {target.owner}: ")
    app = getpass(f"Password for {target.app}: ")
    result = e2e.run(owner, app, commit=commit)
    print(f"browser tests exit code {result.returncode}; "
          f"processes left running (then stopped): {result.stragglers}; "
          f"run folder removed by the runner instead of the launcher: {result.leftover}")
    if not result.ok:
        print(e2e.COMMITTED)
    return 0 if result.ok else 3


def _report(error: BaseException, commit: Commit) -> int:
    """The last word of a run that did not finish: how far the commit got decides it."""
    if isinstance(error, e2e.RunFailed):
        print(error)
        return 3
    if commit.unconfirmed(error):
        print(CommitUncertain())
        return 4
    if commit.succeeded(error):
        print(f"The run was cut short after seeding ({type(error).__name__}). {e2e.COMMITTED}")
        return 3
    if isinstance(error, (e2e.RunRefused, preparation.PreparationRefused, SeedRefused, GuardError)):
        print(error)
    elif isinstance(error, Exception):  # database messages can contain values: show only the kind
        print(f"Failed: {type(error).__name__}. No data was committed.")
    else:
        print(f"Interrupted ({type(error).__name__}). No data was committed.")
    return 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
