"""The public demonstration database: create it once, check it, and reset it.

Not part of the API: no request can reach this, and the web image does not contain this folder.
It runs as the database owner, whose password the web service never has.

A reset is the one destructive operation in the project, so it is narrow:
- only APP_ENV=production, database nexora_demo and its own owner role;
- only the approved Neon endpoint and project, which must also match the label written into the
  database when it was created;
- only if the accounts are exactly the synthetic demo accounts;
- emptying and seeding happen in one transaction, so a failure leaves the data as it was.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

import psycopg
from alembic import command
from psycopg import sql
from sqlalchemy import URL, Connection, Engine, create_engine, pool, text
from sqlalchemy.exc import DBAPIError

from app import seed, seed_data
from app.auth import service as auth_service
from app.auth.passwords import PasswordService
from app.config import AppEnv
from app.db.guard import GuardError, guard_connection
from app.db.runtime import verify_connection
from tooling import preparation

ENVIRONMENT = AppEnv.PRODUCTION
DATABASE = "nexora_demo"
OWNER = "nexora_demo_owner"
APP = "nexora_demo_app"
TABLES = frozenset({"alembic_version", "users", "sessions", "tickets", "ticket_events"})
DATA_TABLES = ("users", "sessions", "tickets", "ticket_events")
LOCK_TIMEOUT_MS = 10_000
BUSY_STATES = {"55P03", "40P01", "40001"}  # lock not available, deadlock, serialization

# A direct Neon endpoint, for example ep-quiet-sun-123456.ap-southeast-1.aws.neon.tech
_NEON_HOST = re.compile(r"ep-[a-z0-9-]+(\.[a-z0-9-]+)*\.neon\.tech")
_PROJECT = re.compile(r"[a-z0-9]+(-[a-z0-9]+)+")
# Safe to place in a connection URL as it is.
_ROLE_PASSWORD = re.compile(r"[A-Za-z0-9_.~-]{24,128}")
_ROLE_CHARACTER = re.compile(r"[A-Za-z0-9_.~-]")


class DemoRefused(RuntimeError):
    """Nothing was changed. The message is safe to show."""


class DemoUnconfirmed(RuntimeError):
    """The commit was not confirmed. The message is safe to show."""


@dataclass(frozen=True)
class Target:
    """The one server that may be changed."""

    host: str
    project_id: str
    port: int = 5432
    tls: tuple[tuple[str, str], ...] = ()

    @property
    def label(self) -> str:
        """Written into the database when it is created, and required afterwards."""
        return f"nexora public demo; synthetic data only; project={self.project_id}; host={self.host}"


def approved_target(host: str, project_id: str, ca_file: str) -> Target:
    """The target named by the person running the command. Only a direct Neon endpoint."""
    if not _NEON_HOST.fullmatch(host) or "-pooler" in host:
        raise DemoRefused("The host must be the direct (not pooled) Neon endpoint, ep-….neon.tech")
    if not _PROJECT.fullmatch(project_id):
        raise DemoRefused("The project id looks wrong: copy it from the Neon project settings")
    return Target(host, project_id, tls=(("sslmode", "verify-full"), ("sslrootcert", ca_file)))


def describe_characters(value: str) -> str:
    """What was received, by count only: never any of the characters themselves."""
    refused = [c for c in value if not _ROLE_CHARACTER.fullmatch(c)]
    spaces = sum(c.isspace() for c in refused)
    controls = sum(not c.isspace() and not c.isprintable() for c in refused)
    return (f"{len(value)} characters received; not allowed: {spaces} spaces, "
            f"{controls} control codes, {len(refused) - spaces - controls} other symbols")


def role_password_problem(value: str) -> str | None:
    """Why this cannot be a database role password, or None."""
    if _ROLE_PASSWORD.fullmatch(value):
        return None
    return f"needs 24 to 128 letters, digits or _ . ~ - ({describe_characters(value)})"


def check_role_passwords(owner_password: str, app_password: str) -> None:
    for label, value in (("owner", owner_password), ("application", app_password)):
        problem = role_password_problem(value)
        if problem:
            raise DemoRefused(f"The {label} role password {problem}")
    if owner_password == app_password:
        raise DemoRefused("The two database role passwords must differ")


def safe_reason(error: psycopg.Error, *passwords: str) -> str:
    """Why the server or the client library refused: never a statement, never a password."""
    if error.sqlstate:  # a statement was refused: its primary message only, not its text
        message = error.diag.message_primary or ""
    else:  # the connection failed: the first attempt is enough
        message = str(error).split("Multiple connection attempts failed")[0]
    message = " ".join(message.split()) or "no message"
    if any(password and password in message for password in passwords):
        return "reason withheld because it contained a password"
    return message


def _read_only(target: Target, database: str, user: str, password: str) -> psycopg.Connection:
    connection = psycopg.connect(
        host=target.host, port=target.port, dbname=database, user=user, password=password,
        connect_timeout=15, **dict(target.tls),
    )
    connection.read_only = True
    return connection


def diagnose(
    target: Target,
    *,
    admin_user: str,
    admin_password: str,
    admin_database: str,
    owner_password: Callable[[], str],
    report: Callable[[str], None],
) -> bool:
    """Say what exists on the server, in read-only transactions. True if provisioning left nothing.

    owner_password is asked for only if the demo database exists, to look inside it.
    """
    try:
        with _read_only(target, admin_database, admin_user, admin_password) as admin:
            version, createdb, createrole, project = admin.execute(
                "SELECT current_setting('server_version'), rolcreatedb, rolcreaterole,"
                " current_setting('neon.project_id', true)"
                " FROM pg_roles WHERE rolname = current_user").fetchone()
            roles = admin.execute(
                "SELECT rolname, rolcanlogin, rolsuper OR rolcreatedb OR rolcreaterole"
                " OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname = ANY(%s)"
                " ORDER BY rolname", ([OWNER, APP],)).fetchall()
            members = admin.execute(
                "SELECT r.rolname, m.rolname, a.set_option, a.inherit_option"
                " FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid"
                " JOIN pg_roles m ON m.oid = a.member WHERE r.rolname = ANY(%s)"
                " ORDER BY 1, 2", ([OWNER, APP],)).fetchall()
            database = admin.execute(
                "SELECT pg_get_userbyid(datdba), shobj_description(oid, 'pg_database')"
                " FROM pg_database WHERE datname = %s", (DATABASE,)).fetchone()
    except psycopg.Error as error:
        raise DemoRefused(
            f"Could not inspect as {admin_user}: {safe_reason(error, admin_password)}"
        ) from None

    report(f"signed in as {admin_user} over verified TLS; PostgreSQL {version}")
    report(f"{admin_user} may create databases: {createdb}; roles: {createrole}")
    report("server reports project id: " + (
        "not reported" if not project else
        "matches" if project == target.project_id else "DIFFERENT from the one entered"))
    for name in (OWNER, APP):
        found = next((r for r in roles if r[0] == name), None)
        report(f"role {name}: " + (
            "does not exist" if found is None else
            f"EXISTS, can sign in: {found[1]}, extra privileges: {found[2]}"))
    for role, member, can_set, inherits in members:
        report(f"membership: {member} in {role}, set role: {can_set}, inherit: {inherits}")
    if database is None:
        report(f"database {DATABASE}: does not exist")
        return not roles
    report(f"database {DATABASE}: EXISTS, owner {database[0]}, label "
           f"{'matches' if database[1] == target.label else 'missing or different'}")

    password = owner_password()
    try:
        with _read_only(target, DATABASE, OWNER, password) as owner:
            tables = [row[0] for row in owner.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")]
            report(f"signed in as {OWNER}; tables: {', '.join(tables) or 'none'}")
            for table in DATA_TABLES:
                if table in tables:
                    count = owner.execute(sql.SQL("SELECT count(*) FROM public.{}").format(
                        sql.Identifier(table))).fetchone()[0]
                    report(f"rows in {table}: {count}")
    except psycopg.Error as error:
        report(f"could not look inside as {OWNER}: {safe_reason(error, password)}")
    return False


def signs_in(target: Target, role: str, password: str) -> bool:
    """False only if the password is refused. Any other failure is raised."""
    try:
        _read_only(target, DATABASE, role, password).close()
    except psycopg.OperationalError as error:
        if "password authentication failed" not in str(error):
            raise
        return False
    return True


def change_app_password(target: Target, current: str, new: str) -> int:
    """The application role changes its own password, so no stronger credential is needed.

    Its other connections are then ended. Returns how many. No data is touched.
    """
    with psycopg.connect(
        host=target.host, port=target.port, dbname=DATABASE, user=APP, password=current,
        autocommit=True, connect_timeout=15, **dict(target.tls),
    ) as connection:
        connection.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(APP), sql.Literal(new)))
        return len(connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE usename = current_user AND pid <> pg_backend_pid()").fetchall())


def account_states(target: Target, app_password: str, passwords: dict[str, str]) -> list[str]:
    """Read-only: whether each demo account can be signed in to with the given passwords.

    Checks the stored hashes here, so no sign-in is attempted and no lock or count is touched.
    """
    hasher = PasswordService()
    with _read_only(target, DATABASE, APP, app_password) as connection:
        rows = {row[0]: row[1:] for row in connection.execute(
            "SELECT email, is_active, must_change_password,"
            " coalesce(locked_until > clock_timestamp(), false), password_hash FROM public.users")}
    lines = []
    for account in seed_data.ACCOUNTS:
        found = rows.get(account.email)
        if found is None:
            lines.append(f"{account.email} ({account.role}): MISSING")
            continue
        active, must_change, locked, stored = found
        given = passwords["admin" if account.role == "admin" else "demo"]
        lines.append(
            f"{account.email} ({account.role}): "
            + ("active" if active else "deactivated" + ("" if not account.active else " UNEXPECTED"))
            + (", must change password" if must_change else "")
            + (", LOCKED for a few minutes" if locked else "")
            + (", saved password matches" if hasher.verify(stored, given)
               else ", saved password DOES NOT MATCH")
        )
    return lines


def engine_for(target: Target, role: str, password: str) -> Engine:
    url = URL.create(
        "postgresql+psycopg", username=role, password=password, host=target.host,
        port=target.port, database=DATABASE, query=dict(target.tls),
    )
    return create_engine(
        url, poolclass=pool.NullPool, hide_parameters=True, connect_args={"connect_timeout": 15}
    )


def _one(connection: Connection, query: str, **values):
    return connection.execute(text(query), values).scalar_one_or_none()


def verify_target(connection: Connection, target: Target) -> bool:
    """Refuse anything but the demo database, as its owner, on the approved target.

    Returns True if the server itself also reported the approved project.
    """
    identity = tuple(connection.execute(
        text("SELECT current_database(), current_user, session_user")).one())
    if identity != (DATABASE, OWNER, OWNER):
        raise DemoRefused(f"Refusing: this is not {DATABASE} as {OWNER}")
    if _one(connection, "SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication"
                        " OR rolbypassrls FROM pg_roles WHERE rolname = current_user"):
        raise DemoRefused("Refusing: the owner role has more power than it needs")
    label = _one(connection, "SELECT shobj_description(oid, 'pg_database') FROM pg_database"
                             " WHERE datname = current_database()")
    if label != target.label:
        raise DemoRefused("Refusing: the database is not labelled as this project and endpoint")
    reported = _one(connection, "SELECT current_setting('neon.project_id', true)")
    if reported and reported != target.project_id:
        raise DemoRefused("Refusing: the server reports a different Neon project")

    tables = set(connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')")).scalars())
    if tables != TABLES:
        raise DemoRefused("Refusing: the tables are not exactly the application's tables")
    revisions = list(connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars())
    if revisions != [preparation.HEAD_REVISION]:
        raise DemoRefused("Refusing: the database is not at the expected schema revision")
    return bool(reported)


def verify_synthetic(connection: Connection) -> None:
    """Empty, or holding exactly the demo accounts. Visitors cannot create or change accounts."""
    found = {tuple(row) for row in connection.execute(
        text("SELECT email, full_name, role, is_active FROM public.users"))}
    expected = {(a.email, a.full_name, a.role, a.active) for a in seed_data.ACCOUNTS}
    if found:
        if found != expected:
            raise DemoRefused("Refusing: the accounts are not exactly the synthetic demo accounts")
        return
    for table in DATA_TABLES:
        if _one(connection, f"SELECT count(*) FROM public.{table}"):
            raise DemoRefused("Refusing: there is data but there are no demo accounts")


def verify_application(target: Target, app_password: str) -> None:
    """Sign in as the API will, and apply the API's own database role guard."""
    engine = engine_for(target, APP, app_password)
    try:
        raw = engine.raw_connection()
        try:
            verify_connection(raw.driver_connection, ENVIRONMENT)
        finally:
            raw.close()
    finally:
        engine.dispose()


def open_admin(target: Target, user: str, password: str, database: str) -> psycopg.Connection:
    return psycopg.connect(
        host=target.host, port=target.port, dbname=database, user=user, password=password,
        autocommit=True, connect_timeout=15, **dict(target.tls),
    )


def already_made(admin: psycopg.Connection) -> bool:
    """True if the demo database or either of its roles exists."""
    return admin.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = %s)"
        " OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = ANY(%s))",
        (DATABASE, [OWNER, APP]),
    ).fetchone()[0]


def provision(
    target: Target,
    *,
    admin_user: str,
    admin_password: str,
    admin_database: str,
    owner_password: str,
    app_password: str,
    report: Callable[[str], None] = lambda line: None,
    connection: psycopg.Connection | None = None,
) -> None:
    """Create the two roles and the database, migrate it and check the application role.

    Uses the given admin connection, which it closes, or opens one.
    Refuses if any of the three names exists. Role passwords are sent once, over the verified
    connection, because the service does not accept a prepared hash.
    """
    check_role_passwords(owner_password, app_password)
    tls = dict(target.tls)
    step = "signing in as the admin role"
    try:
        with connection or open_admin(target, admin_user, admin_password, admin_database) as admin:
            step = "checking what exists"
            if already_made(admin):
                raise DemoRefused(
                    "The demo database or one of its roles already exists. Nothing was changed."
                )
            names = {"d": sql.Identifier(DATABASE), "o": sql.Identifier(OWNER), "a": sql.Identifier(APP)}
            step = "creating the roles"
            for role, password in ((OWNER, owner_password), (APP, app_password)):
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
            step = "granting the owner role"
            admin.execute(sql.SQL("GRANT {o} TO CURRENT_USER WITH INHERIT FALSE, SET TRUE").format(**names))
            step = "creating the database"
            admin.execute(sql.SQL(
                "CREATE DATABASE {d} OWNER {o} ENCODING 'UTF8' TEMPLATE template0").format(**names))
        report("roles and database created")
        step = "signing in as the new owner role"
        with psycopg.connect(
            host=target.host, port=target.port, dbname=DATABASE, user=OWNER,
            password=owner_password, autocommit=True, connect_timeout=15, **tls,
        ) as owner:
            step = "restricting access"
            for statement in (
                "REVOKE CONNECT, TEMPORARY ON DATABASE {d} FROM PUBLIC",
                "GRANT CONNECT ON DATABASE {d} TO {o}, {a}",
                "REVOKE ALL ON SCHEMA public FROM PUBLIC",
                "GRANT USAGE, CREATE ON SCHEMA public TO {o}",
                "GRANT USAGE ON SCHEMA public TO {a}",
            ):
                owner.execute(sql.SQL(statement).format(**names))
            owner.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                names["d"], sql.Literal(target.label)))
        report("access restricted and database labelled")
    except psycopg.Error as error:  # the message could repeat a statement with a password
        reason = safe_reason(error, admin_password, owner_password, app_password)
        advice = (
            "Nothing was changed." if step in ("signing in as the admin role", "checking what exists")
            else "Do not delete anything: run the diagnose command to see what exists."
        )
        raise DemoRefused(
            f"Provisioning failed while {step} ({type(error).__name__}, code {error.sqlstate}): "
            f"{reason}\n{advice}"
        ) from None
    migrate(target, owner_password)
    report(f"schema at revision {preparation.HEAD_REVISION}")
    verify_application(target, app_password)
    report("the application role passes the database guard")


def migrate(target: Target, owner_password: str) -> None:
    engine = engine_for(target, OWNER, owner_password)
    try:
        with engine.connect() as connection:
            guard_connection(connection, ENVIRONMENT, destructive=False)
            connection.rollback()
            config = preparation.alembic_config()
            config.attributes["connection"] = connection
            config.attributes["app_env"] = ENVIRONMENT
            command.upgrade(config, "head")
    finally:
        engine.dispose()


def reset(
    target: Target,
    owner_password: str,
    passwords: seed.SeedPasswords,
    *,
    hasher: PasswordService | None = None,
    step: Callable[[str], None] = lambda name: None,
    lock_timeout_ms: int = LOCK_TIMEOUT_MS,
) -> bool:
    """Empty the demo database and seed it again, in one transaction. Signs everyone out.

    Requests arriving meanwhile wait, and are told the service is busy if it takes too long.
    Returns True if the server reported the approved project.
    """
    passwords.check()
    engine = engine_for(target, OWNER, owner_password)
    committing = False
    try:
        with engine.connect() as connection:
            outer = connection.begin()
            try:
                connection.execute(text(f"SET LOCAL lock_timeout = {int(lock_timeout_ms)}"))
                confirmed = verify_target(connection, target)
                if not _one(connection, "SELECT pg_try_advisory_xact_lock(:k)", k=seed.SEED_LOCK_KEY):
                    raise DemoRefused("Another reset or seed is running. Nothing was changed.")
                _one(connection, "SELECT pg_advisory_xact_lock(:k)", k=auth_service.ADMIN_GUARD_KEY)
                connection.execute(text(
                    "LOCK TABLE public.users, public.sessions, public.tickets, public.ticket_events"
                    " IN ACCESS EXCLUSIVE MODE"))
                verify_synthetic(connection)  # under the locks, so nothing can change afterwards
                connection.execute(text(
                    "TRUNCATE TABLE public.users, public.sessions, public.tickets,"
                    " public.ticket_events RESTART IDENTITY"))
                step("emptied")
                seed.populate(connection, outer, hasher or PasswordService(), passwords, step)
                counts = {t: _one(connection, f"SELECT count(*) FROM public.{t}") for t in DATA_TABLES}
                if (counts["users"], counts["tickets"], counts["sessions"]) != (
                    len(seed_data.ACCOUNTS), len(seed_data.TICKETS), 0
                ):
                    raise DemoRefused("The seeded counts are wrong. Nothing was changed.")
                committing = True
                outer.commit()
                return confirmed
            except BaseException:
                if outer.is_active:
                    outer.rollback()
                raise
    except BaseException as error:
        if committing:
            raise DemoUnconfirmed(
                "The commit was not confirmed. Run the check command before doing anything else."
            ) from error
        if isinstance(error, DBAPIError) and getattr(error.orig, "sqlstate", None) in BUSY_STATES:
            raise DemoRefused("The database was busy. Nothing was changed; try again.") from None
        raise
    finally:
        engine.dispose()


def check(target: Target, owner_password: str, app_password: str) -> tuple[dict[str, int], bool]:
    """Read-only. Returns the row counts and whether the server reported the project."""
    engine = engine_for(target, OWNER, owner_password)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            confirmed = verify_target(connection, target)
            verify_synthetic(connection)
            counts = {t: _one(connection, f"SELECT count(*) FROM public.{t}") for t in DATA_TABLES}
    finally:
        engine.dispose()
    verify_application(target, app_password)
    return counts, confirmed
