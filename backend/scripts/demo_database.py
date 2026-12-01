"""Create, check or reset the public demonstration database. Run it from the backend folder:

    $env:APP_ENV = 'production'
    .venv\\Scripts\\python scripts\\demo_database.py setup --host <host> --project <id>   # once

setup asks for the database name and the Neon admin password (or connection string), generates
every other password and saves them to a new file in NEXORA-demo-secrets in your home folder.

rotate-app replaces the application role's password: it reads the current one from the newest
saved file, writes a new file and puts the new DATABASE_URL on the clipboard. No data changes.

github-secrets --repo <owner/name> checks the database read-only and then stores what the daily
reset needs as GitHub Actions secrets of that repository, which must be private, from the newest
saved file. It needs `gh` signed in.

logins checks the demo accounts read-only against the newest saved file and copies the
administrator's password (or with --copy others, the other accounts') to the clipboard.

The other commands:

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
import re
import secrets
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from getpass import getpass
from pathlib import Path
from urllib.parse import unquote, urlsplit

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import certifi  # noqa: E402
import psycopg  # noqa: E402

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


def run(options: argparse.Namespace) -> int:
    command, unattended = options.command, options.unattended
    target = demo.approved_target(
        options.host or setting("NEXORA_DEMO_DB_HOST", "Neon direct endpoint host: ",
                                unattended=unattended),
        options.project or setting("NEXORA_DEMO_PROJECT_ID", "Neon project id: ",
                                   unattended=unattended),
        certifi.where(),
    )
    if command == "setup":
        return setup(target, options.admin_role, options.admin_database)
    if command == "rotate-app":
        return rotate_app(target)
    if command == "logins":
        return logins(target, options.copy)
    if command == "github-secrets":
        if not options.repo:
            raise demo.DemoRefused("Name the private repository with --repo <owner/name>")
        return github_secrets(target, options.repo)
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


SECRETS_FOLDER = Path.home() / "NEXORA-demo-secrets"
_URL = re.compile(r"""postgres(?:ql)?://[^\s'"]+""")


def admin_password_from(entry: str, target: demo.Target) -> str:
    """Accept the password alone, or Neon's connection string for the same endpoint."""
    found = _URL.search(entry)
    if not found:
        return entry.strip()
    url = urlsplit(found.group())
    if (url.hostname or "").replace("-pooler.", ".") != target.host:
        raise demo.DemoRefused("That connection string is for a different endpoint")
    return unquote(url.password or "")


def sign_in_admin(target: demo.Target, user: str, database: str) -> tuple[psycopg.Connection, str]:
    """Ask until Neon accepts the password. Nothing else is asked before this succeeds."""
    while True:
        entry = hidden(f"Paste the {user} password, or the Neon connection string: ")
        try:
            password = admin_password_from(entry, target)
            if not password:
                raise demo.DemoRefused("Nothing that looks like a password was received")
            return demo.open_admin(target, user, password, database), password
        except demo.DemoRefused as error:
            print(f"  {error}. Try again, or press Ctrl+C to stop.")
        except psycopg.OperationalError as error:
            reason = demo.safe_reason(error, entry, entry.strip())
            if "password authentication failed" not in str(error):
                raise demo.DemoRefused(f"Could not connect. Nothing was changed. {reason}") from None
            print(f"  Neon did not accept it ({len(password)} characters received). Copy it again, "
                  "or press Ctrl+C to stop.")


def check_folder(folder: Path) -> None:
    if any((parent / ".git").exists() for parent in (folder, *folder.parents)):
        raise demo.DemoRefused(f"Refusing to keep passwords inside a Git repository: {folder}")


def save_secrets(folder: Path, content: str) -> Path:
    """A new file only the current user can open. Never replaces one."""
    check_folder(folder)
    folder.mkdir(mode=0o700, exist_ok=True)
    if sys.platform == "win32":
        user = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
        subprocess.run(["icacls", str(folder), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"],
                       check=True, capture_output=True)
    path = folder / f"nexora-demo-{datetime.now():%Y%m%d-%H%M%S-%f}.txt"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                   encoding="utf-8") as handle:
        handle.write(content)
    return path


def setup(target: demo.Target, admin_user: str, admin_database: str,
          folder: Path = SECRETS_FOLDER) -> int:
    """Everything from one admin password: generate, save, create, migrate, seed and check."""
    check_folder(folder)
    if not confirm("Setup", target, unattended=False):
        print("Stopped. Nothing was changed.")
        return 2
    connection, admin_password = sign_in_admin(target, admin_user, admin_database)
    with connection:
        print("Signed in over verified TLS.")
        if demo.already_made(connection):
            raise demo.DemoRefused("The demo database or one of its roles already exists. Nothing "
                                   "was changed; run the diagnose command.")
        owner_password, app_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        passwords = seed.SeedPasswords(secrets.token_urlsafe(12), secrets.token_urlsafe(12))
        demo.check_role_passwords(owner_password, app_password)
        passwords.check()
        # Saved before anything is created, so a password can never be lost half way.
        path = save_secrets(folder, (
            f"NEXORA IT demonstration - {target.host} (project {target.project_id})\n"
            "Copy these into your password manager, then delete this file.\n\n"
            "Render: DATABASE_URL\n"
            f"{database_url(target, app_password)}\n\n"
            f"Database role {demo.OWNER} (never give this to Render): {owner_password}\n"
            f"Database role {demo.APP}: {app_password}\n\n"
            "Temporary demo sign-in passwords (replace before the demo is public)\n"
            f"Administrator: {passwords.admin}\n"
            f"Every other demo account: {passwords.demo}\n"
        ))
        print(f"Passwords generated and saved to: {path}")
        demo.provision(
            target, admin_user=admin_user, admin_password=admin_password,
            admin_database=admin_database, owner_password=owner_password,
            app_password=app_password, report=print, connection=connection,
        )
    confirmed = demo.reset(target, owner_password, passwords)
    counts, _ = demo.check(target, owner_password, app_password)
    print(f"Seeded and checked: {counts['users']} accounts, {counts['tickets']} tickets.")
    report_project(confirmed)
    print(f"\nDone. Your passwords and the DATABASE_URL for Render are in:\n  {path}")
    return 0


def database_url(target: demo.Target, app_password: str) -> str:
    return (f"postgresql+psycopg://{demo.APP}:{app_password}@{target.host}/{demo.DATABASE}"
            "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt")


def app_password_in(text: str, target: demo.Target) -> str | None:
    """The application password in a DATABASE_URL for this endpoint, if the text holds one."""
    for found in re.findall(r"postgresql\+psycopg://\S+", text):
        url = urlsplit(found)
        if url.username == demo.APP and url.hostname == target.host and url.password:
            return unquote(url.password)
    return None


def current_secrets(target: demo.Target, folder: Path) -> tuple[str, str]:
    """The newest saved file for this endpoint and its application password; else ask."""
    for path in sorted(folder.glob("nexora-demo-*.txt"), reverse=True):
        content = path.read_text(encoding="utf-8")
        password = app_password_in(content, target)
        if password:
            print(f"Current password read from {path.name}")
            return content, password
    entry = hidden("Paste the current DATABASE_URL: ").strip()
    password = app_password_in(entry, target)
    if not password:
        raise demo.DemoRefused("That is not this demonstration's DATABASE_URL. Nothing was changed.")
    return f"Render: DATABASE_URL\n{entry}\n", password


def copy_to_clipboard(value: str) -> bool:
    if sys.platform != "win32":
        return False
    return subprocess.run(["clip"], input=value.encode("ascii"), check=False).returncode == 0


def rotate_app(target: demo.Target, folder: Path = SECRETS_FOLDER) -> int:
    check_folder(folder)
    if not confirm("Change the application role's password", target, unattended=False):
        print("Stopped. Nothing was changed.")
        return 2
    content, current = current_secrets(target, folder)
    if not demo.signs_in(target, demo.APP, current):
        raise demo.DemoRefused("The saved application password is not accepted. Nothing was changed.")
    new = secrets.token_urlsafe(32)
    demo.check_role_passwords("-" * 24, new)
    # Saved first, so the new password can never be lost.
    path = save_secrets(folder, content.replace(current, new))
    ended = None
    try:
        ended = demo.change_app_password(target, current, new)
    except psycopg.Error as error:
        reason = demo.safe_reason(error, current, new)
        if demo.signs_in(target, demo.APP, current):
            path.unlink()  # the file made a moment ago, holding a password that was never set
            raise demo.DemoRefused(f"The password was not changed: {reason}") from None
        if not demo.signs_in(target, demo.APP, new):
            raise demo.DemoUnconfirmed(
                f"Neither password was accepted. Keep {path} and the older file.") from None
    demo.verify_application(target, new)
    print("The new password works and the application role passes the database guard.")
    print("Connections ended: " + ("unknown" if ended is None else str(ended)))
    print("The old password is " + ("STILL ACCEPTED: tell your maintainer."
          if demo.signs_in(target, demo.APP, current) else "now refused."))
    print(f"Saved to: {path}")
    if copy_to_clipboard(database_url(target, new)):
        print("The new DATABASE_URL is on your clipboard: paste it into Render's DATABASE_URL.")
    return 0


_SAVED = {
    "owner": re.compile(rf"^Database role {demo.OWNER}\b.*: (\S+)$", re.MULTILINE),
    "application": re.compile(rf"^Database role {demo.APP}: (\S+)$", re.MULTILINE),
    "admin": re.compile(r"^Administrator: (\S+)$", re.MULTILINE),
    "demo": re.compile(r"^Every other demo account: (\S+)$", re.MULTILINE),
}


def saved_passwords(folder: Path = SECRETS_FOLDER) -> dict[str, str]:
    """The passwords in the newest saved file."""
    files = sorted(folder.glob("nexora-demo-*.txt"))
    if not files:
        raise demo.DemoRefused(f"No saved file in {folder}")
    content = files[-1].read_text(encoding="utf-8")
    found = {name: pattern.search(content) for name, pattern in _SAVED.items()}
    missing = [name for name, match in found.items() if not match]
    if missing:
        raise demo.DemoRefused(f"{files[-1].name} lacks the {', '.join(missing)} password")
    print(f"Passwords read from {files[-1].name}")
    return {name: match.group(1) for name, match in found.items()}


def require_private(repository: str) -> None:
    """The database owner's password is stored only where the code around it is not public."""
    done = subprocess.run(["gh", "repo", "view", repository, "--json", "visibility", "--jq",
                           ".visibility"], text=True, capture_output=True, check=False)
    if done.returncode or done.stdout.strip() != "PRIVATE":
        raise demo.DemoRefused(f"{repository} is not a private repository you can see. Nothing was stored.")


def set_github_secret(name: str, value: str, repository: str) -> None:
    """Sent on standard input, so it is never an argument or a line of output."""
    done = subprocess.run(["gh", "secret", "set", name, "--repo", repository], input=value,
                          text=True, capture_output=True, check=False)
    if done.returncode:
        raise demo.DemoRefused(f"GitHub did not accept {name}: {done.stderr.strip()[:200]}")


def github_secrets(target: demo.Target, repository: str, folder: Path = SECRETS_FOLDER) -> int:
    require_private(repository)
    passwords = saved_passwords(folder)
    # Verified before anything is scheduled: the right database, its owner, synthetic data only.
    counts, confirmed = demo.check(target, passwords["owner"], passwords["application"])
    print("Checked read-only: " + ", ".join(f"{table} {count}" for table, count in counts.items()))
    report_project(confirmed)
    print(f"Secrets will be stored in the private repository {repository}.")
    if not confirm("Store the daily reset's secrets in GitHub for", target, unattended=False):
        print("Stopped. Nothing was stored.")
        return 2
    for name, value in (
        ("NEXORA_DEMO_DB_HOST", target.host),
        ("NEXORA_DEMO_PROJECT_ID", target.project_id),
        ("NEXORA_DEMO_OWNER_PASSWORD", passwords["owner"]),
        ("NEXORA_DEMO_ADMIN_PASSWORD", passwords["admin"]),
        ("NEXORA_DEMO_PASSWORD", passwords["demo"]),
    ):
        set_github_secret(name, value, repository)
        print(f"stored {name}")
    return 0


def logins(target: demo.Target, which: str, folder: Path = SECRETS_FOLDER) -> int:
    passwords = saved_passwords(folder)
    for line in demo.account_states(target, passwords["application"], passwords):
        print(line)
    key, label = (("admin", "administrator's") if which == "admin"
                  else ("demo", "other accounts'"))
    if copy_to_clipboard(passwords[key]):
        print(f"\nThe {label} password is on your clipboard. Copy something else when done.")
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
    parser.add_argument("command", choices=["setup", "rotate-app", "logins", "github-secrets", "provision", "check", "reset", "password-test", "diagnose"])
    parser.add_argument("--host", help="Neon direct endpoint host (otherwise asked)")
    parser.add_argument("--project", help="Neon project id (otherwise asked)")
    parser.add_argument("--copy", choices=["admin", "others"], default="admin", help="logins only")
    parser.add_argument("--repo", help="github-secrets only: a private owner/name")
    parser.add_argument("--admin-role", default="neondb_owner", help="setup only")
    parser.add_argument("--admin-database", default="neondb", help="setup only")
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
        return run(options)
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
