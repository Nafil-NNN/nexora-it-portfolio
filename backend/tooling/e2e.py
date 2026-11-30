"""Browser tests with data, on nexora_e2e only.

One run at a time (a lock in the database). The database must be prepared and empty. The demo
data is seeded with random passwords that exist only in memory and in the environment of the
child processes, and the data stays afterwards.

There is no reset: nothing here empties, truncates or deletes database rows. Account addresses
alone cannot show where all the data came from, so there is no reset.

Whatever fails or interrupts once the seed's commit has started is reported as committed or as
unconfirmed, never as "nothing changed". Nothing is retried. A process that is killed, or
interrupted again while it is reporting, can say nothing: treat that as unconfirmed.
"""

import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import URL, text

from app import seed, seed_data
from app.audit import AuditLog
from test_support import audit_temp
from tooling import preparation, processes
from tooling.preparation import Server

BACKEND = Path(__file__).resolve().parents[1]
TESTS = BACKEND.parent / "tests"
RUN_LOCK_KEY = 7_310_004
LAUNCHER_PREFIX = audit_temp.RUN_PREFIX + "e2e-"
TIMEOUT_SECONDS = 15 * 60

COMMITTED = (
    "nexora_e2e HAS CHANGED: the demo data was committed to it and stays there. "
    "It cannot be reset by this tool."
)

# Never inherited by the child processes from the shell that starts the run.
_SCRUB = re.compile(r"(E2E_|RATE_LIMIT_|PG).*|DATABASE_URL|MIGRATION_DATABASE_URL|AUDIT_LOG_DIR")


class RunRefused(RuntimeError):
    """Nothing was changed. The message is safe to show."""


class RunFailed(RuntimeError):
    """The run failed after the seed had committed. The message is safe to show."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"{reason} {COMMITTED}")


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stragglers: int  # processes still running after the command itself had ended
    leftover: bool  # the launcher did not remove this run's folder; the runner did

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.stragglers and not self.leftover


def _child_environment(
    app_password: str, server: Server, passwords: seed.SeedPasswords, run_root: Path
) -> dict:
    target = preparation.TARGETS["e2e"]
    url = URL.create(
        "postgresql+psycopg", username=target.app, password=app_password,
        host=server.host, port=server.port, database=target.database,
    )
    env = {name: value for name, value in os.environ.items() if not _SCRUB.fullmatch(name.upper())}
    return env | {
        "E2E_DATA": "1",
        "E2E_RUN_ROOT": str(run_root),
        "E2E_API_DATABASE_URL": url.render_as_string(hide_password=False),
        "E2E_ADMIN_EMAIL": seed_data.ADMIN.email,
        "E2E_ADMIN_PASSWORD": passwords.admin,
        "E2E_DEMO_PASSWORD": passwords.demo,
    }


def _remove_run_folder(path: Path) -> bool:
    """Remove this run's own folder, by its exact path, if it is still there. No other folder
    is looked for. Call only when every child process has ended.
    """
    if not os.path.lexists(path):
        return False
    own = audit_temp.AuditTemp()
    own.root = path
    own.remove()  # refuses a link, another kind of name or another place
    return True


def _remove_seed_folder(audit: audit_temp.AuditTemp) -> str | None:
    """Remove the seed's own audit folder. Returns why it could not be, and never raises, so
    that it cannot replace what happened to the seed.
    """
    folder = audit.root
    try:
        audit.remove()
    except BaseException as error:
        print(f"WARNING: temporary audit folder not removed ({type(error).__name__}). "
              f"Delete it if it is still there: {folder}")
        return type(error).__name__
    return None


def _seed(
    app_password: str, server: Server, passwords: seed.SeedPasswords, commit: seed.Commit
) -> tuple[seed.SeedResult, str | None]:
    """The seed's outcome, and why its temporary audit folder could not be removed, if so."""
    audit = audit_temp.AuditTemp()  # seeding must not write the project's audit log
    try:
        directory = audit.new_dir()
        engine = seed.engine_for("e2e", app_password, directory, host=server.host, port=server.port)
        try:
            result = seed.seed(
                engine, preparation.TARGETS["e2e"].app_env, passwords, AuditLog(directory),
                commit=commit)
        finally:
            seed._dispose(engine)
    except BaseException:
        _remove_seed_folder(audit)  # warns if it fails; the seed's own failure stands
        raise
    return result, _remove_seed_folder(audit)


def run(
    owner_password: str,
    app_password: str,
    *,
    server: Server = Server(),
    arguments: tuple[str, ...] = (),
    command: list[str] | None = None,  # tests replace the launcher
    commit: seed.Commit | None = None,  # the caller's record of how far the seed's commit got
) -> RunResult:
    commit = seed.Commit() if commit is None else commit
    try:
        return _run(owner_password, app_password, server, arguments, command, commit)
    except BaseException as error:
        if isinstance(error, RunFailed):
            raise
        if commit.unconfirmed(error):
            if isinstance(error, seed.CommitUncertain):
                raise
            raise seed.CommitUncertain() from error
        if isinstance(error, seed.CommittedNotRecorded):
            raise RunFailed(
                "The seed was cut short after its commit, so audit records may be missing and "
                "the browser tests were not run.") from error
        if commit.succeeded(error):
            raise RunFailed(
                f"The browser run failed or was cut short ({type(error).__name__}).") from error
        raise


def _run(
    owner_password: str,
    app_password: str,
    server: Server,
    arguments: tuple[str, ...],
    command: list[str] | None,
    commit: seed.Commit,
) -> RunResult:
    node = shutil.which("node")
    if command is None:
        if node is None:
            raise RunRefused("Node.js was not found")
        command = [node, str(TESTS / "run.mjs"), *arguments]
    target = preparation.TARGETS["e2e"]
    owner = preparation.engine_for(target, target.owner, owner_password, server, read_only=False)
    try:
        with owner.connect() as lock:
            if not lock.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": RUN_LOCK_KEY}).scalar_one():
                raise RunRefused("Another browser test run is using nexora_e2e. Nothing was changed.")
            lock.commit()  # a session lock: held until this connection closes

            found = preparation.check("e2e", owner_password, app_password, server)
            if found.state != preparation.READY:
                raise RunRefused("nexora_e2e is not prepared; run the preparation script first")
            if any(found.rows.values()):
                raise RunRefused(
                    "nexora_e2e holds data. Nothing was changed. Resetting it is disabled."
                )

            passwords = seed.SeedPasswords(secrets.token_urlsafe(18), secrets.token_urlsafe(18))
            seeded, not_removed = _seed(app_password, server, passwords, commit)
            if seeded.outcome != seed.SEEDED:
                raise RunRefused("nexora_e2e was not empty at seeding time. Nothing was changed.")
            problems = []
            if seeded.audit_failures:
                problems.append(f"{seeded.audit_failures} audit record(s) could not be written")
            if not_removed:
                problems.append(f"the seed's temporary audit folder could not be removed ({not_removed})")
            if problems:
                reason = " and ".join(problems)
                raise RunFailed(f"{reason[0].upper()}{reason[1:]}, so the browser tests were not run.")

            run_root = Path(tempfile.mkdtemp(prefix=LAUNCHER_PREFIX))
            try:
                outcome = processes.run(
                    command, cwd=TESTS,
                    env=_child_environment(app_password, server, passwords, run_root),
                    timeout=TIMEOUT_SECONDS,
                )
            finally:
                leftover = _remove_run_folder(run_root)  # every child has ended by now
    finally:
        try:
            owner.dispose()
        except Exception as error:  # must not replace the outcome of the run
            print(f"WARNING: a database connection did not close cleanly ({type(error).__name__})")
    return RunResult(outcome.returncode, stragglers=outcome.stragglers, leftover=leftover)
