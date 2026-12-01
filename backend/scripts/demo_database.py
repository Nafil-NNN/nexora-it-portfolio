"""Create, check or reset the public demonstration database. Run it from the backend folder:

    $env:APP_ENV = 'production'
    .venv\\Scripts\\python scripts\\demo_database.py provision    # once, on a new Neon project
    .venv\\Scripts\\python scripts\\demo_database.py check        # read-only
    .venv\\Scripts\\python scripts\\demo_database.py reset        # deletes and reseeds the demo data
    .venv\\Scripts\\python scripts\\demo_database.py password-test  # try typing; connects nowhere
    .venv\\Scripts\\python scripts\\demo_database.py diagnose     # read-only: what exists on Neon

The endpoint host and project id are asked for, or read from NEXORA_DEMO_DB_HOST and
NEXORA_DEMO_PROJECT_ID. Passwords are asked for at hidden prompts: they are never arguments and
are not stored. Typing shows one * for each character received, and a new password that is not
acceptable is asked for again. `reset --unattended` reads them from the environment instead, for a scheduled
job that keeps them as secrets.

Exit codes: 0 done; 1 refused or failed with nothing changed; 2 not started; 4 unconfirmed.
"""

import argparse
import os
import sys
from collections.abc import Callable
from getpass import getpass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import certifi  # noqa: E402

from app import seed, seed_data  # noqa: E402
from app.auth.passwords import policy_problem  # noqa: E402
from app.cli import has_console  # noqa: E402
from app.db.guard import GuardError  # noqa: E402
from tooling import demo  # noqa: E402


def setting(name: str, question: str, *, unattended: bool) -> str:
    value = os.environ.get(name, "")
    if not value and not unattended:
        value = input(question)
    return value.strip()


def hidden(question: str) -> str:
    """One * for each character received, so a paste that did not arrive can be seen."""
    return getpass(question, echo_char="*")


def new_secret(question: str, problem: Callable[[str], str | None]) -> str:
    """Ask until the entry is acceptable and repeated exactly. Ctrl+C stops."""
    while True:
        value = hidden(question)
        found = problem(value)
        if found:
            print(f"  Not accepted: {found}. Try again, or press Ctrl+C to stop.")
        elif hidden("Repeat it: ") != value:
            print("  The two entries differ. Try again.")
        else:
            return value


def differing(problem: Callable[[str], str | None], other: str) -> Callable[[str], str | None]:
    return lambda value: problem(value) or (
        "it must differ from the previous password" if value == other else None
    )


def secret(name: str, question: str, *, unattended: bool) -> str:
    if unattended:
        value = os.environ.get(name, "")
        if not value:
            raise demo.DemoRefused(f"{name} is not set")
        return value
    return hidden(question)


def demo_passwords(*, unattended: bool) -> seed.SeedPasswords:
    admin_question = "Demo administrator password (12-128 characters): "
    other_question = "Password for the other demo accounts: "
    if unattended:
        passwords = seed.SeedPasswords(
            secret("NEXORA_DEMO_ADMIN_PASSWORD", admin_question, unattended=True),
            secret("NEXORA_DEMO_PASSWORD", other_question, unattended=True),
        )
    else:
        admin = new_secret(admin_question, policy_problem)
        passwords = seed.SeedPasswords(
            admin, new_secret(other_question, differing(policy_problem, admin)))
    passwords.check()
    return passwords


def confirm(action: str, target: demo.Target, *, unattended: bool) -> bool:
    print(f"{action}: database {demo.DATABASE} on {target.host} (project {target.project_id}).")
    if unattended:
        return os.environ.get("NEXORA_DEMO_CONFIRM") == demo.DATABASE
    return input(f"Type the database name ({demo.DATABASE}) to continue: ").strip() == demo.DATABASE


def admin_names() -> tuple[str, str]:
    return (
        setting("NEXORA_DEMO_ADMIN_ROLE", "Neon admin role [neondb_owner]: ",
                unattended=False) or "neondb_owner",
        setting("NEXORA_DEMO_ADMIN_DATABASE", "Neon default database [neondb]: ",
                unattended=False) or "neondb",
    )


def diagnose(target: demo.Target) -> int:
    print(f"Read-only look at {target.host}. Nothing will be changed.")
    admin_user, admin_database = admin_names()
    clean = demo.diagnose(
        target, admin_user=admin_user, admin_database=admin_database,
        admin_password=hidden(f"Password for {admin_user} (from Neon): "),
        owner_password=lambda: hidden(f"Password for the database role {demo.OWNER}: "),
        report=print,
    )
    print("Result: no demo roles or database exist. provision can be run." if clean else
          "Result: something already exists. Do not run provision; share the lines above.")
    return 0


def run(command: str, unattended: bool) -> int:
    target = demo.approved_target(
        setting("NEXORA_DEMO_DB_HOST", "Neon direct endpoint host: ", unattended=unattended),
        setting("NEXORA_DEMO_PROJECT_ID", "Neon project id: ", unattended=unattended),
        certifi.where(),
    )
    if command == "diagnose":
        return diagnose(target)
    if command != "check" and not confirm(command.capitalize(), target, unattended=unattended):
        print("Stopped. Nothing was changed.")
        return 2
    owner_name = f"Password for the database role {demo.OWNER}: "

    if command == "check":
        counts, confirmed = demo.check(
            target,
            secret("NEXORA_DEMO_OWNER_PASSWORD", owner_name, unattended=False),
            secret("NEXORA_DEMO_APP_PASSWORD", f"Password for the database role {demo.APP}: ",
                   unattended=False),
        )
        print("Rows: " + ", ".join(f"{table} {count}" for table, count in counts.items()))
        report_project(confirmed)
        return 0

    if command == "provision":
        admin_user, admin_database = admin_names()
        admin_password = hidden(f"Password for {admin_user} (from Neon): ")
        print("Choose two NEW database passwords, 24 or more letters and digits, from a password "
              "manager. You will need both again.")
        owner_password = new_secret(
            f"New password for {demo.OWNER}: ", demo.role_password_problem)
        app_password = new_secret(
            f"New password for {demo.APP}: ", differing(demo.role_password_problem, owner_password))
        demo.check_role_passwords(owner_password, app_password)
        passwords = demo_passwords(unattended=False)
        demo.provision(
            target, admin_user=admin_user, admin_password=admin_password,
            admin_database=admin_database, owner_password=owner_password,
            app_password=app_password, report=print,
        )
    else:
        owner_password = secret("NEXORA_DEMO_OWNER_PASSWORD", owner_name, unattended=unattended)
        passwords = demo_passwords(unattended=unattended)

    confirmed = demo.reset(target, owner_password, passwords)
    print(f"Seeded {len(seed_data.ACCOUNTS)} synthetic accounts and {len(seed_data.TICKETS)} tickets.")
    report_project(confirmed)
    if command == "provision":
        print("\nDATABASE_URL for the web service (put the application password in place of <...>):")
        print(f"postgresql+psycopg://{demo.APP}:<application password>@{target.host}/{demo.DATABASE}"
              "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt")
    return 0


def password_test() -> int:
    """Say what the terminal delivers, without showing, keeping or sending it."""
    print("Nothing is stored or sent. Enter a password the way you would when provisioning.")
    value = hidden("Password: ")
    matches = hidden("Repeat it: ") == value
    problem = demo.role_password_problem(value)
    print(demo.describe_characters(value))
    print(f"Acceptable as a database role password: {'no' if problem else 'yes'}")
    print(f"Repeat matches: {'yes' if matches else 'no'}")
    return 0 if matches and not problem else 1


def report_project(confirmed: bool) -> None:
    print("Project id: confirmed by the server." if confirmed else
          "Project id: matches the database label; the server does not report it.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="demo_database.py")
    parser.add_argument("command", choices=["provision", "check", "reset", "password-test", "diagnose"])
    parser.add_argument("--unattended", action="store_true", help="reset only: no prompts")
    options = parser.parse_args(argv)
    if options.unattended and options.command != "reset":
        parser.error("--unattended is for reset only")
    is_test = options.command == "password-test"
    if not is_test and os.environ.get("APP_ENV") != demo.ENVIRONMENT.value:
        print(f"Set APP_ENV to {demo.ENVIRONMENT.value} in this shell.")
        return 2
    if not options.unattended and not has_console():
        print("Run this in an interactive terminal so the password prompts stay hidden.")
        return 2
    try:
        if is_test:
            return password_test()
        return run(options.command, options.unattended)
    except demo.DemoUnconfirmed as error:
        print(error)
        return 4
    except (demo.DemoRefused, seed.SeedRefused, GuardError) as error:
        print(error)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.")
        return 1
    except Exception as error:  # database messages can contain values: show only the kind
        print(f"Failed: {type(error).__name__}. Run the check command to see the current state.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
