"""Local administrator commands. Run from the backend folder, in your own terminal:

    .venv\\Scripts\\python -m app.cli create-admin
    .venv\\Scripts\\python -m app.cli reset-admin-password

Passwords are asked for at hidden prompts and are never arguments, so they do not end up in
the shell history. The database comes from the same guarded settings as the API.
"""

import argparse
import sys
from getpass import getpass

from app.audit import AuditLog
from app.auth import service
from app.auth.passwords import PasswordService
from app.config import SettingsError, load_settings
from app.db.guard import GuardError
from app.db.runtime import create_app_engine, session_factory
from app.users import rules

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


def clean_email(value: str) -> str:
    try:
        return rules.email(value)
    except ValueError as problem:
        raise service.AdminError(str(problem)) from None


def clean_name(value: str) -> str:
    try:
        return rules.full_name(value)
    except ValueError as problem:
        raise service.AdminError(str(problem)) from None


def new_password() -> str:
    first = getpass("New password (12-128 characters): ")
    if getpass("Repeat it: ") != first:
        raise service.AdminError("The two passwords differ")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    parser.add_argument("command", choices=["create-admin", "reset-admin-password"])
    command = parser.parse_args(argv).command
    if not has_console():
        print("Run this in an interactive terminal so the password prompts stay hidden.")
        return 2
    action = "user.create" if command == "create-admin" else "user.password_reset"
    audit = None
    try:
        settings = load_settings()
        audit = AuditLog(settings.audit_log_dir)
        audit.check()  # do not change an account that could not be recorded
        engine = create_app_engine(settings)
        try:
            factory = session_factory(engine)
            email = clean_email(input("Administrator email: "))
            if command == "create-admin":
                name = clean_name(input("Full name: "))
                target = service.create_first_admin(factory, PasswordService(), email, name, new_password())
                message = "Administrator created."
            else:
                target = service.reset_admin_password(factory, PasswordService(), email, new_password())
                message = "Temporary password set. All of that account's sessions were signed out."
            # A local command has no signed-in actor.
            audit.record(action, "success", actor_id=None, target_id=target, source="cli")
            print(message)
            if audit.failures:
                print("WARNING: the change was made but could not be written to the audit log.")
        finally:
            engine.dispose()
    except service.AdminError as error:
        audit.record(action, "refused", actor_id=None, target_id=None,
                     reason="COMMAND_REFUSED", source="cli")
        print(error)
        return 1
    except (SettingsError, GuardError) as error:
        print(error)
        return 1
    except OSError as error:
        print(f"Cannot write the audit log: {type(error).__name__}. Nothing was changed.")
        return 1
    except Exception as error:  # database messages can contain values: show only the kind
        print(f"Failed: {type(error).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
