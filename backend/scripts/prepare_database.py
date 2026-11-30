"""Check, and only with --apply change, the schema of nexora_dev or nexora_e2e.

Run it yourself in a terminal, from the backend folder:
    $env:APP_ENV = 'test';        .venv\\Scripts\\python scripts\\prepare_database.py e2e
    $env:APP_ENV = 'development'; .venv\\Scripts\\python scripts\\prepare_database.py dev

Without --apply nothing can change: the session is read-only. With --apply the migrations are
run after a second check and a typed confirmation. nexora_test is never touched. You are asked
for the owner and application role passwords at hidden prompts; they are not stored.
"""

import argparse
import os
import sys
from datetime import datetime
from getpass import getpass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.cli import has_console  # noqa: E402
from app.db.guard import GuardError  # noqa: E402
from tooling import preparation  # noqa: E402


def describe(found: preparation.Inventory) -> str:
    rows = ", ".join(f"{table} {count}" for table, count in sorted(found.rows.items())) or "no tables"
    return f"state: {found.state}; revision: {found.revision or 'none'}; rows: {rows}"


def record(target: preparation.Target, lines: list[str]) -> None:
    path = BACKEND / f"db-preparation-{target.database}.log"  # ignored by Git, no credentials
    stamp = f"{datetime.now().astimezone():%Y-%m-%d %H:%M %z}"
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join([f"{target.database}, {stamp}", *lines, ""]) + "\n")
    except OSError as error:  # the outcome stands whether or not it could be written down
        print(f"WARNING: could not write {path.name} ({type(error).__name__}). Outcome: {lines[-1]}")
        return
    print(f"Recorded in {path.name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prepare_database.py")
    parser.add_argument("target", choices=sorted(preparation.TARGETS))
    parser.add_argument("--apply", action="store_true", help="run the migrations after checking")
    options = parser.parse_args(argv)
    target = preparation.TARGETS[options.target]
    if os.environ.get("APP_ENV") != target.app_env.value:
        print(f"Set APP_ENV to {target.app_env.value} in this shell for the {options.target} target.")
        return 2
    if not has_console():
        print("Run this in an interactive terminal so the password prompts stay hidden.")
        return 2

    mode = "apply" if options.apply else "check only"
    print(f"{mode}: {target.database} on localhost:5432")
    try:
        owner = getpass(f"Password for {target.owner}: ")
        app = getpass(f"Password for {target.app}: ")
        found = preparation.check(options.target, owner, app)
        print(describe(found))
        plan = "nothing to do" if found.state == preparation.READY else (
            f"migrate to revision {preparation.head_revision()}")
        print(f"plan: {plan}")
        if not options.apply:
            record(target, [mode, describe(found), f"plan: {plan}", "result: nothing changed"])
            return 0
        if input(f"Type the database name ({target.database}) to apply: ").strip() != target.database:
            print("Stopped. Nothing was changed.")
            return 2
        before, after = preparation.apply(options.target, owner, app)
    except (preparation.PreparationRefused, GuardError) as error:
        print(error)
        return 1
    except preparation.VerificationFailed as error:
        print(f"APPLIED BUT NOT VERIFIED: {error}\nDo not use the database. Nothing was rolled back.")
        record(target, [mode, f"result: applied, verification FAILED: {error}"])
        return 3
    except Exception as error:  # database messages can contain values: show only the kind
        print(f"Failed: {type(error).__name__}. Run the check again to see the state.")
        return 1
    record(target, [mode, f"before: {describe(before)}", f"after: {describe(after)}",
                    "result: verified"])
    print("Verified: " + describe(after))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
