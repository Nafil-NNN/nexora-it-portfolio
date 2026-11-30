"""Exact database and role guards. A name suffix is never enough.

Checked before any schema change or test run. Anything not listed is refused.
"""

from sqlalchemy import Connection, text

from app.config import AppEnv

# (APP_ENV, database, role that runs migrations) -> role that receives the table grants
MIGRATION_TARGETS: dict[tuple[AppEnv, str, str], str] = {
    (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_owner"): "nexora_app",
    (AppEnv.TEST, "nexora_test", "nexora_test_owner"): "nexora_test_app",
    (AppEnv.TEST, "nexora_e2e", "nexora_test_owner"): "nexora_test_app",
    (AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_owner"): "nexora_demo_app",
}


class GuardError(RuntimeError):
    """The connection is not an allowed target. Nothing has been changed."""


def check_migration_target(
    app_env: AppEnv, database: str, current_user: str, session_user: str, *, destructive: bool
) -> str:
    """Return the application role to grant to, or raise GuardError."""
    if current_user != session_user:
        raise GuardError(f"current_user {current_user!r} differs from session_user {session_user!r}")
    try:
        app_role = MIGRATION_TARGETS[(app_env, database, current_user)]
    except KeyError:
        raise GuardError(
            f"Refusing: APP_ENV={app_env}, database={database!r}, role={current_user!r} "
            "is not an allowed migration target"
        ) from None
    if destructive:
        require_destructive_allowed(app_env)
    return app_role


def require_destructive_allowed(app_env: AppEnv) -> None:
    """Called by every downgrade: dropping tables is for the test environment only."""
    if app_env is not AppEnv.TEST:
        raise GuardError("Refusing: downgrade is allowed only when APP_ENV is test")


def guard_connection(connection: Connection, app_env: AppEnv, *, destructive: bool) -> str:
    """Read the real identity of an open connection and check it."""
    database, current_user, session_user = connection.execute(
        text("SELECT current_database(), current_user, session_user")
    ).one()
    return check_migration_target(
        app_env, database, current_user, session_user, destructive=destructive
    )
