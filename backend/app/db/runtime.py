"""The API's database engine, guarded on every new connection.

Before a connection is used, the real database and role must be an exact allowed pair for
APP_ENV, and the role must have no more power than the application needs. The only
production target is the public demonstration database.
"""

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from app.config import AppEnv, Settings
from app.db.guard import GuardError

LOCK_TIMEOUT_MS = 5000
STATEMENT_TIMEOUT_MS = 15_000  # production only: bounds how long one statement may run
# Connections for one API process. A request that cannot get one in time is told to retry.
POOL_SIZE = 5
MAX_OVERFLOW = 10
POOL_TIMEOUT_SECONDS = 5

# (APP_ENV, database, role) the API may run as. Production is the public demonstration only.
RUNTIME_TARGETS: frozenset[tuple[AppEnv, str, str]] = frozenset(
    {
        (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_app"),
        (AppEnv.TEST, "nexora_test", "nexora_test_app"),
        (AppEnv.TEST, "nexora_e2e", "nexora_test_app"),
        (AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_app"),
    }
)

# The only table privileges the application role may hold. Everything else is refused, including
# privileges on tables that are not listed here (alembic_version, or anything unexpected).
_EXCESS_QUERY = """
WITH me AS (SELECT oid FROM pg_roles WHERE rolname = current_user),
spaces AS (
  SELECT oid, nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
),
relations AS (
  SELECT c.oid, c.relkind,
         CASE WHEN s.nspname <> 'public' THEN '{}'::text[]
              WHEN c.relname = 'users' THEN '{SELECT,INSERT,UPDATE}'::text[]
              WHEN c.relname = 'sessions' THEN '{SELECT,INSERT,UPDATE,DELETE}'::text[]
              WHEN c.relname = 'tickets' THEN '{SELECT,INSERT,UPDATE}'::text[]
              WHEN c.relname = 'ticket_events' THEN '{SELECT,INSERT}'::text[]
              ELSE '{}'::text[] END AS allowed
    FROM pg_class c JOIN spaces s ON s.oid = c.relnamespace
   WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
),
tables AS (SELECT oid, allowed FROM relations WHERE relkind <> 'S'),
every(privilege) AS (
  VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'),
         ('TRIGGER'), ('MAINTAIN')
),
by_column(privilege) AS (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES'))

SELECT 'role has special attributes' FROM pg_roles
 WHERE rolname = current_user
   AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
UNION ALL
SELECT 'role is a member of another role' FROM pg_auth_members WHERE member = (SELECT oid FROM me)
UNION ALL
SELECT 'role owns database objects' FROM pg_shdepend
 WHERE refclassid = 'pg_authid'::regclass AND refobjid = (SELECT oid FROM me) AND deptype = 'o'
UNION ALL
SELECT 'role has extra database privileges'
 WHERE has_database_privilege(current_database(), 'CREATE, TEMPORARY, CONNECT WITH GRANT OPTION')
UNION ALL
SELECT 'role has extra schema privileges' FROM spaces
 WHERE has_schema_privilege(oid, 'CREATE, USAGE WITH GRANT OPTION')
UNION ALL
SELECT 'role has more table privileges than needed' FROM tables t CROSS JOIN every e
 WHERE (e.privilege <> ALL (t.allowed) AND has_table_privilege(t.oid, e.privilege))
    OR has_table_privilege(t.oid, e.privilege || ' WITH GRANT OPTION')
UNION ALL
SELECT 'role has more column privileges than needed' FROM tables t CROSS JOIN by_column c
 WHERE (c.privilege <> ALL (t.allowed) AND has_any_column_privilege(t.oid, c.privilege))
    OR has_any_column_privilege(t.oid, c.privilege || ' WITH GRANT OPTION')
UNION ALL
SELECT 'role has sequence privileges' FROM relations
 WHERE CASE WHEN relkind = 'S' THEN has_sequence_privilege(oid, 'USAGE, SELECT, UPDATE') ELSE false END
UNION ALL
SELECT 'role can run a SECURITY DEFINER function' FROM pg_proc p JOIN spaces s ON s.oid = p.pronamespace
 WHERE p.prosecdef AND has_function_privilege(p.oid, 'EXECUTE')
UNION ALL
SELECT 'role can switch off triggers and foreign keys'
 WHERE current_setting('session_replication_role') <> 'origin'
    OR has_parameter_privilege('session_replication_role', 'SET')
UNION ALL
SELECT 'schema search path does not start at public'
 WHERE current_schema() IS DISTINCT FROM 'public'
"""


def check_runtime_identity(app_env: AppEnv, database: str, current_user: str, session_user: str) -> None:
    if current_user != session_user:
        raise GuardError("Refusing: current_user differs from session_user")
    if (app_env, database, current_user) not in RUNTIME_TARGETS:
        raise GuardError(
            f"Refusing: APP_ENV={app_env}, database={database!r}, role={current_user!r} "
            "is not an allowed application target"
        )


def require_defined_target(app_env: AppEnv) -> None:
    if not any(env is app_env for env, _, _ in RUNTIME_TARGETS):
        raise GuardError(f"Refusing: no database target is defined for APP_ENV={app_env}")


def verify_connection(dbapi_connection, app_env: AppEnv) -> None:
    require_defined_target(app_env)
    with dbapi_connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user, session_user")
        check_runtime_identity(app_env, *cursor.fetchone())
        cursor.execute(_EXCESS_QUERY)
        problems = sorted({row[0] for row in cursor.fetchall()})
    dbapi_connection.rollback()
    if problems:
        raise GuardError(f"Refusing: {'; '.join(problems)}")


def create_app_engine(settings: Settings) -> Engine:
    """Build the engine. Nothing connects until the database is first needed."""
    options = f"-c lock_timeout={LOCK_TIMEOUT_MS}"
    if settings.app_env is AppEnv.PRODUCTION:
        options += f" -c statement_timeout={STATEMENT_TIMEOUT_MS}"
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        hide_parameters=True,  # keeps hashes and tokens out of error messages and logs
        connect_args={"connect_timeout": 10, "options": options},
    )

    @event.listens_for(engine, "connect")
    def _guard(dbapi_connection, _record) -> None:
        try:
            verify_connection(dbapi_connection, settings.app_env)
        except Exception:
            dbapi_connection.close()
            raise

    return engine


def session_factory(engine: Engine) -> sessionmaker[OrmSession]:
    """One short-lived ORM session per unit of work; transactions are always explicit."""
    return sessionmaker(engine, expire_on_commit=False, autoflush=False)
