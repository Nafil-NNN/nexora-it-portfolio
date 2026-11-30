"""Check, and only when asked apply, the schema of nexora_dev or nexora_e2e.

Check is the default and runs in a read-only session. Apply takes a lock, checks again under it,
signs in as the application role, runs the migrations (one transaction, so a failure leaves
nothing behind) and verifies the result. Nothing here downgrades, drops or empties anything.
nexora_test is not a target.

Only two states are accepted: an untouched database, which can be migrated, and one fully at the
head revision, which is verified. A partly migrated database is refused, because its exact
schema is not verified here. A new migration needs this module extended first.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Connection, Engine, create_engine, text
from sqlalchemy.pool import NullPool

from app.config import AppEnv
from app.db.guard import GuardError, guard_connection
from app.db.models import Base
from app.db.runtime import verify_connection

BACKEND = Path(__file__).resolve().parents[1]
PREPARE_LOCK_KEY = 7_310_003


class PreparationRefused(RuntimeError):
    """Nothing was changed. The message is safe to show."""


class VerificationFailed(RuntimeError):
    """The migrations were applied, but the result is not what it should be."""


@dataclass(frozen=True)
class Server:
    host: str = "localhost"
    port: int = 5432


@dataclass(frozen=True)
class Target:
    app_env: AppEnv
    database: str
    owner: str
    app: str
    unreachable: tuple[str, ...]  # databases the application role must not be able to connect to


TARGETS: dict[str, Target] = {
    "dev": Target(AppEnv.DEVELOPMENT, "nexora_dev", "nexora_owner", "nexora_app",
                  ("nexora_test", "nexora_e2e")),
    "e2e": Target(AppEnv.TEST, "nexora_e2e", "nexora_test_owner", "nexora_test_app",
                  ("nexora_dev",)),
}

# The revision this module knows how to verify, and what the application role may do there.
HEAD_REVISION = "0003"
_PARTIAL_REVISIONS = ("0001", "0002")
_GRANTS = {
    "users": {"SELECT", "INSERT", "UPDATE"},
    "sessions": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "tickets": {"SELECT", "INSERT", "UPDATE"},
    "ticket_events": {"SELECT", "INSERT"},
    "alembic_version": set(),
}
_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN")

EMPTY, READY = "empty", "ready"


class ApplicationRoleUnverified(RuntimeError):
    """The application role could not sign in or is not what it must be."""


@dataclass
class Inventory:
    state: str = EMPTY
    revision: str | None = None
    rows: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def alembic_config() -> Config:
    return Config(str(BACKEND / "alembic.ini"))


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def engine_for(target: Target, role: str, password: str, server: Server, *, read_only: bool) -> Engine:
    url = URL.create(
        "postgresql+psycopg", username=role, password=password,
        host=server.host, port=server.port, database=target.database,
    )
    options = "-c lock_timeout=5000"
    if read_only:
        options += " -c default_transaction_read_only=on"
    return create_engine(
        url, poolclass=NullPool, hide_parameters=True,
        connect_args={"connect_timeout": 10, "options": options},
    )


def _release(close: Callable[[], None], *, committed: bool = False) -> None:
    """Close or dispose without letting a failure replace the outcome of what was done.

    An interrupt is passed on while nothing has been committed, so that it still stops the work.
    """
    try:
        close()
    except BaseException as error:
        if not committed and not isinstance(error, Exception):
            raise
        note = " The migration IS COMMITTED." if committed else ""
        print(f"WARNING: a database connection did not close cleanly ({type(error).__name__}).{note}")


def _all(connection: Connection, sql: str, **values) -> list:
    return connection.execute(text(sql), values).all()


def _one(connection: Connection, sql: str, **values):
    return connection.execute(text(sql), values).scalar_one()


def _check_roles_and_database(connection: Connection, target: Target, problems: list[str]) -> None:
    owner = _one(connection,
                 "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")
    if owner != target.owner:
        problems.append(f"the database is owned by {owner!r}, not {target.owner!r}")
    roles = _all(
        connection,
        "SELECT rolname, rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls"
        " FROM pg_roles WHERE rolname IN (:owner, :app)", owner=target.owner, app=target.app,
    )
    if {name for name, _ in roles} != {target.owner, target.app}:
        problems.append("the owner or application role is missing")
        return
    problems += [f"role {name} has special attributes" for name, special in roles if special]
    if _one(
        connection,
        "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid IN (m.member, m.roleid)"
        " WHERE r.rolname IN (:owner, :app)", owner=target.owner, app=target.app,
    ):
        problems.append("the owner or application role takes part in a role membership")
    if _all(
        connection,
        "SELECT 1 FROM pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a"
        " WHERE d.datname = current_database() AND a.grantee = 0",
    ):
        problems.append("PUBLIC has privileges on the database")
    for privilege, wanted in (("CONNECT", True), ("CREATE", False), ("TEMPORARY", False)):
        if _one(connection, "SELECT has_database_privilege(:app, current_database(), :p)",
                app=target.app, p=privilege) is not wanted:
            problems.append(f"application role {'lacks' if wanted else 'has'} {privilege} on the database")
    for other in target.unreachable:
        if _all(connection,
                "SELECT 1 FROM pg_database WHERE datname = :d"
                " AND has_database_privilege(:app, oid, 'CONNECT')", d=other, app=target.app):
            problems.append(f"application role can connect to {other}")


def _check_schema(connection: Connection, target: Target, problems: list[str]) -> None:
    schemas = [row[0] for row in _all(
        connection,
        "SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'",
    )]
    if schemas != ["public"]:
        problems.append(f"unexpected schemas: {sorted(set(schemas) - {'public'}) or 'public missing'}")
        return
    if _all(
        connection,
        "SELECT 1 FROM pg_namespace n, aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a"
        " WHERE n.nspname = 'public' AND a.grantee = 0",
    ):
        problems.append("PUBLIC has privileges on the public schema")
    for role, privilege, wanted in (
        (target.app, "USAGE", True), (target.app, "CREATE", False),
        (target.owner, "USAGE", True), (target.owner, "CREATE", True),
    ):
        if _one(connection, "SELECT has_schema_privilege(:r, 'public', :p)", r=role, p=privilege) is not wanted:
            problems.append(f"{role} {'lacks' if wanted else 'has'} {privilege} on the public schema")
    unwanted = {
        "functions": "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
                     " WHERE n.nspname = 'public'",
        "types": "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace"
                 " WHERE n.nspname = 'public' AND t.typtype IN ('d', 'e', 'r', 'm')",
        "extensions": "SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql'",
        "triggers": "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal",
        "event triggers": "SELECT count(*) FROM pg_event_trigger",
        "rules": "SELECT count(*) FROM pg_rules WHERE schemaname = 'public'",
        "row security policies": "SELECT count(*) FROM pg_policy",
        "default privileges": "SELECT count(*) FROM pg_default_acl",
        "publications": "SELECT count(*) FROM pg_publication",
    }
    problems += [f"unexpected {label}" for label, sql in unwanted.items() if _one(connection, sql)]


def _check_relations(connection: Connection, target: Target, found: Inventory) -> None:
    relations = _all(
        connection,
        "SELECT c.relname, c.relkind, pg_get_userbyid(c.relowner) FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'",
    )
    problems = found.problems
    if any(kind not in ("r", "i", "S") for _, kind, _ in relations):
        problems.append("unexpected views or other relations in the public schema")
    if any(owner != target.owner for _, _, owner in relations):
        problems.append("an object in the public schema has an unexpected owner")
    tables = {name for name, kind, _ in relations if kind == "r"}
    if not tables:
        if relations:
            problems.append("objects without any table in the public schema")
        return

    if "alembic_version" not in tables:
        problems.append("tables exist that this project's migrations did not create")
        return
    versions = [row[0] for row in _all(connection, "SELECT version_num FROM public.alembic_version")]
    if not versions or (len(versions) == 1 and versions[0] in _PARTIAL_REVISIONS):
        found.revision = versions[0] if versions else None
        problems.append("partly migrated; only an untouched or fully prepared database is accepted")
        return
    if versions != [HEAD_REVISION]:
        problems.append("unknown migration revision")
        return
    found.revision = HEAD_REVISION
    expected = set(_GRANTS)
    if tables != expected:
        problems.append(
            f"tables do not match revision {found.revision}: unexpected {sorted(tables - expected)},"
            f" missing {sorted(expected - tables)}"
        )
        return
    for table in sorted(tables):
        for privilege in _PRIVILEGES:
            has = _one(connection, "SELECT has_table_privilege(:r, :t, :p)",
                       r=target.app, t=f"public.{table}", p=privilege)
            if has is not (privilege in _GRANTS[table]):
                problems.append(f"unexpected grant state: {privilege} on {table}")
        if table != "alembic_version":
            found.rows[table] = _one(connection, f"SELECT count(*) FROM public.{table}")


def inventory(connection: Connection, target: Target) -> Inventory:
    """Read what is there. The connection must be the target's owner role."""
    guard_connection(connection, target.app_env, destructive=False)
    if _one(connection, "SELECT current_database()") != target.database:
        raise PreparationRefused(f"This is not {target.database}")
    if _one(connection, "SELECT current_user") != target.owner:
        raise PreparationRefused(f"Connect as {target.owner}")
    found = Inventory()
    if head_revision() != HEAD_REVISION:
        found.problems.append("there is a migration this tool does not know how to verify")
    _check_roles_and_database(connection, target, found.problems)
    _check_schema(connection, target, found.problems)
    _check_relations(connection, target, found)

    if found.revision == HEAD_REVISION:
        found.state = READY
        context = MigrationContext.configure(connection)
        if not found.problems and compare_metadata(context, Base.metadata):
            found.problems.append("the tables differ from the application's models")
    return found


def _refuse_problems(found: Inventory) -> None:
    if found.problems:
        raise PreparationRefused("Stopped, nothing changed:\n  - " + "\n  - ".join(found.problems))


def _verify_application_role(
    target: Target, password: str, server: Server, *, committed: bool = False
) -> None:
    """Sign in as the application role: right password, right identity, no excess privilege.

    Works before the tables exist as well as after.
    """
    engine = engine_for(target, target.app, password, server, read_only=True)
    try:
        raw = engine.raw_connection()
        try:
            connection = raw.driver_connection
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_database(), current_user, session_user")
                identity = tuple(cursor.fetchone())
            connection.rollback()
            if identity != (target.database, target.app, target.app):
                raise ApplicationRoleUnverified("the application sign-in has an unexpected identity")
            verify_connection(connection, target.app_env)
        finally:
            _release(raw.close, committed=committed)
    except ApplicationRoleUnverified:
        raise
    except GuardError as error:
        raise ApplicationRoleUnverified(str(error)) from None
    except Exception as error:  # database messages can contain values: show only the kind
        raise ApplicationRoleUnverified(
            f"the application role {target.app} could not sign in ({type(error).__name__})"
        ) from None
    finally:
        _release(engine.dispose, committed=committed)


def _verify_before_change(target: Target, password: str, server: Server) -> None:
    try:
        _verify_application_role(target, password, server)
    except ApplicationRoleUnverified as error:
        raise PreparationRefused(f"Stopped, nothing changed: {error}") from None


def check(name: str, owner_password: str, app_password: str, server: Server = Server()) -> Inventory:
    """Read-only. Raises PreparationRefused if anything is unexpected."""
    target = TARGETS[name]
    engine = engine_for(target, target.owner, owner_password, server, read_only=True)
    try:
        connection = engine.connect()
        try:
            found = inventory(connection, target)
        finally:
            _release(connection.close)
    finally:
        _release(engine.dispose)
    _refuse_problems(found)
    _verify_before_change(target, app_password, server)
    return found


def apply(name: str, owner_password: str, app_password: str, server: Server = Server()) -> tuple[Inventory, Inventory]:
    """Migrate an untouched database to head. Returns the inventory before and after."""
    target = TARGETS[name]
    engine = engine_for(target, target.owner, owner_password, server, read_only=False)
    committed = False
    try:
        connection = engine.connect()
        try:
            guard_connection(connection, target.app_env, destructive=False)
            if not _one(connection, "SELECT pg_try_advisory_lock(:k)", k=PREPARE_LOCK_KEY):
                raise PreparationRefused("Another preparation is running. Nothing was changed.")
            before = inventory(connection, target)  # checked again, now under the lock
            _refuse_problems(before)
            _verify_before_change(target, app_password, server)  # before anything is changed
            connection.rollback()  # the session lock stays; Alembic starts its own transaction
            if before.state == READY:
                return before, before  # verified just now; nothing to change
            config = alembic_config()
            config.attributes["connection"] = connection
            config.attributes["app_env"] = target.app_env
            command.upgrade(config, "head")
            committed = True  # from here on every failure must say so
            try:
                after = inventory(connection, target)
                if after.problems or after.state != READY:
                    raise VerificationFailed("; ".join(after.problems) or "not at the head revision")
                if any(after.rows.values()):
                    raise VerificationFailed("a freshly migrated table holds rows")
                _verify_application_role(target, app_password, server, committed=True)
                connection.rollback()
            except VerificationFailed:
                raise
            except BaseException as error:
                detail = str(error) if isinstance(error, ApplicationRoleUnverified) else type(error).__name__
                raise VerificationFailed(detail) from None
        finally:
            _release(connection.close, committed=committed)  # releases the lock
    finally:
        _release(engine.dispose, committed=committed)
    return before, after
