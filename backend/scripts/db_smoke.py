"""Read-only database smoke test: SELECT 1 through SQLAlchemy and psycopg.

Connects only to the two test databases with the low-privilege test role.
The password is asked for at a hidden prompt and is never stored or printed.
The session is read-only, so nothing in the database can change.

Run it yourself in a terminal, from the backend folder:
    .venv\\Scripts\\python scripts\\db_smoke.py
"""

import sys
from getpass import getpass
from pathlib import Path

from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import OperationalError

ROLE = "nexora_test_app"
DATABASES = ("nexora_test", "nexora_e2e")
RESULTS = Path(__file__).resolve().parents[1] / "db-smoke.log"  # ignored by Git

QUERY = text(
    "SELECT 1, current_database(), current_user, session_user,"
    " current_setting('transaction_read_only'), current_setting('server_version')"
)


def check(database: str, password: str) -> tuple[bool, str]:
    url = URL.create(
        "postgresql+psycopg",
        username=ROLE,
        password=password,
        host="localhost",
        port=5432,
        database=database,
    )
    engine = create_engine(
        url,
        connect_args={"connect_timeout": 10, "options": "-c default_transaction_read_only=on"},
    )
    try:
        with engine.connect() as connection:
            one, db, user, session_user, read_only, server = connection.execute(QUERY).one()
    finally:
        engine.dispose()
    ok = (one, db, user, session_user, read_only) == (1, database, ROLE, ROLE, "on")
    detail = f"select={one} db={db} user={user} session_user={session_user} read_only={read_only} server={server}"
    return ok, detail


def has_console() -> bool:
    """True only for a real terminal. On Windows the NUL device also passes isatty()."""
    if not sys.stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    import msvcrt

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_uint32())))


def main() -> int:
    if not has_console():
        print("Run this in an interactive terminal so the password prompt stays hidden.")
        return 2

    lines: list[str] = []
    for attempt in range(1, 4):
        password = getpass(f"Password for {ROLE} (attempt {attempt} of 3): ")
        lines, wrong_password = [], False
        for database in DATABASES:
            try:
                ok, detail = check(database, password)
            except OperationalError as error:
                message = " ".join(str(error.orig).split())
                wrong_password = "password authentication failed" in message
                ok, detail = False, message
            lines.append(f"{'PASS' if ok else 'FAIL'} | {ROLE} -> {database} | {detail}")
            if wrong_password:
                break
        if not wrong_password:
            break
        print("Wrong password.")

    report = "\n".join(lines)
    print(report)
    RESULTS.write_text(report + "\n", encoding="utf-8")
    return 0 if len(lines) == len(DATABASES) and all(line.startswith("PASS") for line in lines) else 1


if __name__ == "__main__":
    sys.exit(main())
