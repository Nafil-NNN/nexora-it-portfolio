"""Create the synthetic demo data. Run from the backend folder, in your own terminal:

    $env:APP_ENV = 'development'; .venv\\Scripts\\python -m app.seed dev
    $env:APP_ENV = 'test';        .venv\\Scripts\\python -m app.seed e2e

It writes only to an empty nexora_dev or nexora_e2e. If the demo set is already there it says so
and changes nothing; with any other data it refuses. There is no reset or delete option.

All or nothing: everything runs in one transaction. Accounts and tickets are made by the same
services the API uses, whose own transactions become savepoints inside it. Audit records are
written only after the commit.

You are asked for the database password, an administrator password and one password shared by
the other demo accounts, at hidden prompts. None is stored, printed or taken as an argument.

Exit codes: 0 seeded or already there; 1 refused, failed or interrupted with nothing committed;
2 not started; 3 committed, but audit records may be missing or the command was cut short;
4 the commit was not confirmed.
"""

import argparse
import logging
import os
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path

from sqlalchemy import URL, Connection, Engine, func, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from app import seed_data as data
from app.audit import AuditLog
from app.auth import service as auth_service
from app.auth import sessions
from app.auth.passwords import PasswordService, policy_problem
from app.auth.rate_limit import RateLimits
from app.cli import has_console
from app.config import AUDIT_LOG_DIR, AppEnv, Settings
from app.db.guard import GuardError
from app.db.models import Session as UserSession
from app.db.models import Ticket, TicketEvent, User
from app.db.runtime import create_app_engine
from app.tickets import service as ticket_service
from app.users import service as user_service

# (APP_ENV, database, role). nexora_test and production are deliberately absent.
TARGETS: dict[str, tuple[AppEnv, str, str]] = {
    "dev": (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_app"),
    "e2e": (AppEnv.TEST, "nexora_e2e", "nexora_test_app"),
}
SEED_LOCK_KEY = 7_310_002  # one seed at a time in a database

logger = logging.getLogger("nexora.seed")

SEEDED = "seeded"
ALREADY_SEEDED = "already seeded"


class SeedRefused(RuntimeError):
    """Nothing was changed. The message is safe to show."""


class CommitUncertain(RuntimeError):
    """The commit was not confirmed: the data may or may not be there."""

    def __init__(self) -> None:
        super().__init__(
            "The commit was not confirmed, so the demo data may or may not be there. "
            "Do not run this again: first look at the row counts with the read-only check, "
            "scripts/prepare_database.py without --apply."
        )


class CommittedNotRecorded(RuntimeError):
    """The data is committed; the seed was cut short before it had finished afterwards."""

    def __init__(self) -> None:
        super().__init__(
            "The demo data IS committed, but the seed was cut short afterwards, "
            "so some of its audit records may be missing."
        )


NOT_COMMITTED, UNCERTAIN, COMMITTED = "not committed", "uncertain", "committed"


class Commit:
    """How far the seed's one commit got.

    The caller creates it and keeps it, so that whatever is raised afterwards, by closing,
    disposing or an interrupt, cannot hide the outcome. Use a new one for every seed.
    """

    def __init__(self) -> None:
        self.state = NOT_COMMITTED

    def unconfirmed(self, error: BaseException) -> bool:
        return self.state == UNCERTAIN or isinstance(error, CommitUncertain)

    def succeeded(self, error: BaseException) -> bool:
        return self.state == COMMITTED or isinstance(error, CommittedNotRecorded)


@dataclass(frozen=True)
class SeedPasswords:
    admin: str
    demo: str  # shared by every account except the administrator

    def check(self) -> None:
        for label, value in (("Administrator password", self.admin), ("Demo password", self.demo)):
            problem = policy_problem(value)
            if problem:
                raise SeedRefused(f"{label}: {problem}")
        if self.admin == self.demo:
            raise SeedRefused("The two passwords must differ")

    def __repr__(self) -> str:
        return "SeedPasswords(***)"


@dataclass(frozen=True)
class SeedResult:
    outcome: str
    accounts: int = 0
    tickets: int = 0
    further_tickets: int = 0  # created since seeding, when already seeded
    audit_failures: int = 0  # records that could not be written; the data is committed anyway


def check_target(app_env: AppEnv, database: str, current_user: str, session_user: str) -> None:
    if current_user != session_user or (app_env, database, current_user) not in TARGETS.values():
        raise SeedRefused(
            f"Refusing: APP_ENV={app_env}, database={database!r}, role={current_user!r} "
            "is not an allowed seed target"
        )


def _count(connection: Connection, model) -> int:
    return connection.execute(select(func.count()).select_from(model)).scalar_one()


def inspect(connection: Connection) -> tuple[str, int]:
    """'empty', or 'seeded' with the number of tickets added since. Anything else is refused."""
    try:
        counts = [_count(connection, model) for model in (User, UserSession, Ticket, TicketEvent)]
    except ProgrammingError as error:
        if getattr(error.orig, "sqlstate", None) == "42P01":  # undefined table
            raise SeedRefused("The database is not prepared: its tables are missing") from None
        raise
    if not any(counts):
        return "empty", 0

    found = {
        (row.email, row.full_name, row.role, row.is_active)
        for row in connection.execute(select(User.email, User.full_name, User.role, User.is_active))
    }
    expected = {(a.email, a.full_name, a.role, a.active) for a in data.ACCOUNTS}
    emails = {a.key: a.email for a in data.ACCOUNTS}
    wanted = {(t.title, emails[t.requester]) for t in data.TICKETS}
    present = {
        (row.title, row.email)
        for row in connection.execute(
            select(Ticket.title, User.email).join(User, User.id == Ticket.requester_id)
        )
    }
    if found != expected or not wanted <= present:
        raise SeedRefused(
            "Refusing: the database holds data that is not the complete demo set. "
            "Nothing was changed."
        )
    return "seeded", counts[2] - len(data.TICKETS)


class _Seeding:
    """The steps, all through the services, on sessions that join the outer transaction."""

    def __init__(
        self,
        factory: sessionmaker[OrmSession],
        hasher: PasswordService,
        passwords: SeedPasswords,
        step: Callable[[str], None],
    ) -> None:
        self.factory, self.hasher, self.passwords, self.step = factory, hasher, passwords, step
        self.limits = RateLimits()
        self.ids: dict[str, int] = {}
        self.identities: dict[str, sessions.Identity] = {}
        self.audit: list[tuple[str, int | None, int]] = []  # (action, actor, target)

    def _identity(self, signed_in: auth_service.SignedIn) -> sessions.Identity:
        token_hash = sessions.hash_cookie(signed_in.session.cookie_value)
        return sessions.authenticate(self.factory, token_hash)[0]

    def _sign_in(self, email: str, password: str) -> sessions.Identity:
        return self._identity(auth_service.login(self.factory, self.hasher, email, password, None))

    def accounts(self) -> None:
        admin = data.ADMIN
        self.ids[admin.key] = auth_service.create_first_admin(
            self.factory, self.hasher, admin.email, admin.full_name, self.passwords.admin
        )
        self.audit.append(("user.create", None, self.ids[admin.key]))
        self.identities[admin.key] = self._sign_in(admin.email, self.passwords.admin)
        self.step("account admin")

        for account in data.ACCOUNTS:
            if account.key == admin.key:
                continue
            # Random, in memory only, replaced at once by the shared demo password.
            temporary = secrets.token_urlsafe(24)
            user = user_service.create_user(
                self.factory, self.hasher, self.identities[admin.key], email=account.email,
                full_name=account.full_name, role=account.role, temporary_password=temporary,
            )
            self.ids[account.key] = user.id
            self.audit.append(("user.create", self.ids[admin.key], user.id))
            first = self._sign_in(account.email, temporary)
            changed = auth_service.change_password(
                self.factory, self.hasher, self.limits, first, temporary, self.passwords.demo
            )
            self.identities[account.key] = self._identity(changed)
            self.step(f"account {account.key}")

    def tickets(self) -> None:
        admin = self.identities[data.ADMIN_KEY]
        for number, demo in enumerate(data.TICKETS, start=1):
            view = ticket_service.create_ticket(
                self.factory, self.identities[demo.requester], title=demo.title,
                description=demo.description, priority=demo.priority,
            )
            for action in data.STORIES[demo.story]:
                if action[0] == "assign":
                    view = ticket_service.assign_ticket(
                        self.factory, admin, view.id,
                        assignee_id=self.ids[action[1]], version=view.version,
                    )
                else:
                    who, status, note = action
                    view = ticket_service.change_status(
                        self.factory, self.identities[who], view.id,
                        status=status, version=view.version, note=note,
                    )
            self.step(f"ticket {number}")

    def leavers(self) -> None:
        admin = self.identities[data.ADMIN_KEY]
        for account in data.ACCOUNTS:
            if account.active:
                continue
            user_service.update_user(
                self.factory, self.hasher, admin, self.ids[account.key],
                user_service.Changes(is_active=False),
            )
            self.audit.append(("user.deactivate", admin.user_id, self.ids[account.key]))
            self.step(f"deactivate {account.key}")

    def sign_out(self) -> None:
        """No session is left behind. Deactivated accounts have none already."""
        for account in data.ACCOUNTS:
            if account.active:
                identity = self.identities[account.key]
                auth_service.logout(self.factory, identity, identity.csrf_token)
        self.step("sign out")


def seed(
    engine: Engine,
    app_env: AppEnv,
    passwords: SeedPasswords,
    audit: AuditLog,
    *,
    hasher: PasswordService | None = None,
    step: Callable[[str], None] = lambda name: None,
    commit: Commit | None = None,
) -> SeedResult:
    """Seed an empty demo database in one transaction.

    `step` is called after each part; tests use it to fail or pause the work part way.
    `commit` records how far the commit got. Once it has started, whatever goes wrong is raised
    as CommitUncertain or CommittedNotRecorded, never as an ordinary failure.
    """
    commit = Commit() if commit is None else commit
    try:
        return _seed(engine, app_env, passwords, audit, hasher, step, commit)
    except BaseException as error:
        if commit.state == UNCERTAIN and not isinstance(error, CommitUncertain):
            raise CommitUncertain() from error
        if commit.state == COMMITTED and not isinstance(error, CommittedNotRecorded):
            raise CommittedNotRecorded() from error
        raise


def _seed(
    engine: Engine,
    app_env: AppEnv,
    passwords: SeedPasswords,
    audit: AuditLog,
    hasher: PasswordService | None,
    step: Callable[[str], None],
    commit: Commit,
) -> SeedResult:
    passwords.check()
    audit.check()  # do not change accounts that could not be recorded
    try:
        with engine.connect() as connection:
            outer = connection.begin()
            try:
                check_target(app_env, *connection.execute(
                    text("SELECT current_database(), current_user, session_user")).one())
                if not connection.execute(
                    select(func.pg_try_advisory_xact_lock(SEED_LOCK_KEY))
                ).scalar_one():
                    raise SeedRefused("Another seed is running. Nothing was changed.")
                # Also keeps the create-admin command waiting until this transaction ends.
                connection.execute(select(func.pg_advisory_xact_lock(auth_service.ADMIN_GUARD_KEY)))
                state, further = inspect(connection)
                if state == "seeded":
                    outer.rollback()
                    return SeedResult(ALREADY_SEEDED, further_tickets=further)

                work = populate(connection, outer, hasher or PasswordService(), passwords, step)
                commit.state = UNCERTAIN  # until the commit returns, nothing is known
                outer.commit()
                commit.state = COMMITTED
            except BaseException:
                if outer.is_active:
                    outer.rollback()
                raise
    except Exception as error:
        if commit.state != COMMITTED:
            raise
        # The commit succeeded; only closing the connection failed. Carry on and say so.
        logger.warning("seed: committed, but the connection did not close cleanly (%s)",
                       type(error).__name__)

    # The data is committed. A record that cannot be written is counted and reported, not undone.
    failures = audit.failures
    for action, actor_id, target_id in work.audit:
        audit.record(action, "success", actor_id=actor_id, target_id=target_id, source="cli")
    return SeedResult(
        SEEDED, accounts=len(data.ACCOUNTS), tickets=len(data.TICKETS),
        audit_failures=audit.failures - failures,
    )


def populate(
    connection: Connection,
    outer,
    hasher: PasswordService,
    passwords: SeedPasswords,
    step: Callable[[str], None],
) -> _Seeding:
    """Create the demo set inside the caller's open transaction. The caller commits it."""
    # Each service's "transaction" becomes a savepoint: nothing commits on its own.
    factory = sessionmaker(
        bind=connection, join_transaction_mode="create_savepoint",
        expire_on_commit=False, autoflush=False,
    )
    work = _Seeding(factory, hasher, passwords, step)
    work.accounts()
    work.tickets()
    work.leavers()
    work.sign_out()
    if not connection.in_transaction() or not outer.is_active:
        raise RuntimeError("the outer transaction ended early")
    return work


def engine_for(
    target: str, password: str, audit_dir: Path, *, host: str = "localhost", port: int = 5432
) -> Engine:
    """The API's own guarded engine for a seed target."""
    app_env, database, role = TARGETS[target]
    url = URL.create(
        "postgresql+psycopg", username=role, password=password,
        host=host, port=port, database=database,
    )
    settings = Settings(
        _env_file=None, app_env=app_env, database_url=url.render_as_string(hide_password=False),
        allowed_origin="http://localhost:5173", audit_log_dir=audit_dir,
    )
    return create_app_engine(settings)


def _dispose(engine: Engine) -> None:
    """A failure while closing must not be reported as a failure of what was already done."""
    try:
        engine.dispose()
    except Exception as error:
        logger.warning("seed: the database connections did not close cleanly (%s)",
                       type(error).__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.seed", description="Create demo data.")
    parser.add_argument("target", choices=sorted(TARGETS))
    name = parser.parse_args(argv).target
    commit = Commit()
    try:
        return _command(name, commit)
    except BaseException as error:  # whatever happened, say how far the commit got
        return _report(error, commit)


def _command(name: str, commit: Commit) -> int:
    app_env, database, role = TARGETS[name]
    if os.environ.get("APP_ENV") != app_env.value:
        print(f"Set APP_ENV to {app_env.value} in this shell for the {name} target.")
        return 2
    if not has_console():
        print("Run this in an interactive terminal so the password prompts stay hidden.")
        return 2
    audit_dir = Path(os.environ.get("AUDIT_LOG_DIR") or AUDIT_LOG_DIR)

    print(f"This adds synthetic demo data to {database} as {role}. Stop the API first.")
    if input(f"Type the database name ({database}) to continue: ").strip() != database:
        print("Stopped. Nothing was changed.")
        return 2
    password = getpass(f"Password for the database role {role}: ")
    admin = getpass("New demo administrator password (12-128 characters): ")
    demo = getpass("New password for the other demo accounts: ")
    if getpass("Repeat the administrator password: ") != admin:
        raise SeedRefused("The administrator passwords differ")
    if getpass("Repeat the demo password: ") != demo:
        raise SeedRefused("The demo passwords differ")
    passwords = SeedPasswords(admin, demo)
    passwords.check()
    engine = engine_for(name, password, audit_dir)
    try:
        result = seed(engine, app_env, passwords, AuditLog(audit_dir), commit=commit)
    finally:
        _dispose(engine)

    if result.outcome == ALREADY_SEEDED:
        print(f"The demo data is already there. Nothing was changed "
              f"({result.further_tickets} further tickets).")
        return 0
    print(f"Seeded {result.accounts} accounts and {result.tickets} tickets.")
    print("Demo accounts: " + ", ".join(a.email for a in data.ACCOUNTS if a.active))
    if result.audit_failures:
        print(f"WARNING: the data IS committed, but {result.audit_failures} audit records "
              "could not be written.")
        return 3
    return 0


def _report(error: BaseException, commit: Commit) -> int:
    """The last word of a command that did not finish: how far the commit got decides it."""
    if commit.unconfirmed(error):
        print(CommitUncertain())
        return 4
    if commit.succeeded(error):
        if isinstance(error, CommittedNotRecorded):
            print(error)
        else:
            print("The demo data IS committed. The command was cut short afterwards "
                  f"({type(error).__name__}).")
        return 3
    if isinstance(error, (SeedRefused, GuardError)):
        print(error)
    elif isinstance(error, Exception):  # database messages can contain values: show only the kind
        print(f"Failed: {type(error).__name__}. Nothing was changed.")
    else:
        print(f"Interrupted ({type(error).__name__}). Nothing was changed.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
