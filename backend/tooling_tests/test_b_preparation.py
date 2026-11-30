"""The database preparation: check-only by default, every stop condition, apply and verify."""

import builtins
import functools
from types import SimpleNamespace

import pytest
from alembic import op
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import AppEnv
from app.db.guard import GuardError
from db_tests import support as db_support
from scripts import prepare_database
from tooling import preparation
from tooling_tests import support


def state(server, name="e2e"):
    return support.check(server, name).state


def test_check_of_an_untouched_database_changes_nothing(empty):
    found = support.check(empty, "e2e")
    assert (found.state, found.revision, found.rows, found.problems) == (preparation.EMPTY, None, {}, [])
    assert support.relations(empty) == []


def test_the_check_session_cannot_write(empty):
    target = preparation.TARGETS["e2e"]
    engine = preparation.engine_for(
        target, target.owner, empty.passwords[target.owner], support.where(empty), read_only=True)
    try:
        with pytest.raises(DBAPIError, match="read-only"), engine.begin() as connection:
            connection.execute(text("CREATE TABLE public.should_not_exist (id int)"))
    finally:
        engine.dispose()


@pytest.mark.parametrize("name", ["e2e", "dev"])
def test_apply_then_check_and_apply_again(empty, name):
    database = preparation.TARGETS[name].database
    before, after = support.apply(empty, name)
    assert (before.state, after.state, after.revision) == (preparation.EMPTY, preparation.READY, "0003")
    assert set(after.rows.values()) == {0}
    tables = support.relations(empty, database)
    assert state(empty, name) == preparation.READY

    before, after = support.apply(empty, name)
    assert before.state == after.state == preparation.READY
    assert support.relations(empty, database) == tables
    other = "nexora_dev" if database == "nexora_e2e" else "nexora_e2e"
    assert support.relations(empty, other) == support.relations(empty, "nexora_test") == []


def test_a_prepared_database_with_rows_is_still_ready(prepared):
    prepared.run("nexora_e2e", "INSERT INTO users (email, full_name, password_hash, role)"
                               " VALUES ('kept@example.com', 'Kept', 'x', 'employee')")
    before, after = support.apply(prepared, "e2e")
    assert before.state == after.state == preparation.READY
    assert after.rows["users"] == 1


def downgrade(server, revision):
    target = preparation.TARGETS["e2e"]
    engine = preparation.engine_for(
        target, target.owner, server.passwords[target.owner], support.where(server), read_only=False)
    db_support.alembic(engine, "downgrade", revision, AppEnv.TEST)
    engine.dispose()


# A partly migrated database is refused, with or without rows.


@pytest.mark.parametrize("revision, rows", [
    ("0001", False), ("0001", True), ("0002", False), ("base", False),
])
def test_a_partly_migrated_database_is_refused_and_unchanged(prepared, revision, rows):
    downgrade(prepared, revision)
    if rows:
        prepared.run("nexora_e2e", "INSERT INTO users (email, full_name, password_hash, role)"
                                   " VALUES ('kept@example.com', 'Kept', 'x', 'employee')")
    before = support.relations(prepared)
    for action in (support.check, support.apply):
        with pytest.raises(preparation.PreparationRefused, match="partly migrated"):
            action(prepared, "e2e")
    assert support.relations(prepared) == before


def test_a_migration_this_tool_cannot_verify_stops_it(empty, monkeypatch):
    monkeypatch.setattr(preparation, "head_revision", lambda: "0004")
    with pytest.raises(preparation.PreparationRefused, match="does not know how to verify"):
        support.apply(empty, "e2e")
    assert support.relations(empty) == []


# The application role must work before anything is migrated.


def wrong_app_password(server, action, name="e2e"):
    owner, _ = support.credentials(server, name)
    return action(name, owner, "not-the-application-password", support.where(server))


@pytest.mark.parametrize("action", [preparation.check, preparation.apply], ids=["check", "apply"])
def test_a_wrong_application_password_leaves_an_untouched_database_untouched(empty, action):
    with pytest.raises(preparation.PreparationRefused, match="could not sign in") as caught:
        wrong_app_password(empty, action)
    assert "not-the-application-password" not in str(caught.value)
    assert support.relations(empty) == []


def test_a_wrong_application_password_on_a_prepared_database_claims_no_change(prepared):
    before = support.relations(prepared)
    with pytest.raises(preparation.PreparationRefused, match="nothing changed"):
        wrong_app_password(prepared, preparation.apply)
    assert support.relations(prepared) == before


def test_another_identity_behind_the_application_sign_in_is_refused(empty):
    """A role setting that makes the session act as someone else."""
    empty.run("postgres",
              "GRANT nexora_owner TO nexora_test_app",
              "ALTER ROLE nexora_test_app IN DATABASE nexora_e2e SET role = 'nexora_owner'")
    try:
        target = preparation.TARGETS["e2e"]
        with pytest.raises(preparation.ApplicationRoleUnverified, match="identity"):
            preparation._verify_application_role(
                target, empty.passwords[target.app], support.where(empty))
    finally:
        empty.run("postgres", "REVOKE nexora_owner FROM nexora_test_app",
                  "ALTER ROLE nexora_test_app IN DATABASE nexora_e2e RESET role")


# Each unexpected thing stops both check and apply, and nothing changes.
# (statements to create it, statements to undo what outlives the database, expected message)
ON_UNTOUCHED = {
    "foreign table": (["CREATE TABLE public.mystery (id int)"], [], "unexpected owner|did not create"),
    "extra schema": (["CREATE SCHEMA extra"], [], "unexpected schemas"),
    "function": (["CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'"], [],
                 "unexpected functions"),
    "type": (["CREATE TYPE public.colour AS ENUM ('red')"], [], "unexpected types"),
    "default privileges": (
        ["ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO nexora_test_app"], [],
        "unexpected default privileges"),
    "public connect": (["GRANT CONNECT ON DATABASE nexora_e2e TO PUBLIC"], [],
                       "PUBLIC has privileges on the database"),
    "public schema usage": (["GRANT USAGE ON SCHEMA public TO PUBLIC"], [],
                            "PUBLIC has privileges on the public schema"),
    "app may create": (["GRANT CREATE ON SCHEMA public TO nexora_test_app"], [], "has CREATE"),
    "app temporary": (["GRANT TEMPORARY ON DATABASE nexora_e2e TO nexora_test_app"], [], "has TEMPORARY"),
    "app attribute": (["ALTER ROLE nexora_test_app CREATEDB"],
                      ["ALTER ROLE nexora_test_app NOCREATEDB"], "special attributes"),
    "membership": (["GRANT nexora_test_owner TO nexora_test_app"],
                   ["REVOKE nexora_test_owner FROM nexora_test_app"], "membership"),
    "app reaches dev": (["GRANT CONNECT ON DATABASE nexora_dev TO nexora_test_app"],
                        ["REVOKE CONNECT ON DATABASE nexora_dev FROM nexora_test_app"],
                        "can connect to nexora_dev"),
    "database owner": (["ALTER DATABASE nexora_e2e OWNER TO postgres",
                        "GRANT CONNECT ON DATABASE nexora_e2e TO nexora_test_owner"], [],
                       "is owned by"),
}
ON_PREPARED = {
    "extra table": (["CREATE TABLE public.mystery (id int)"], [], "unexpected owner|do not match"),
    "view": (["CREATE VIEW public.v AS SELECT 1 AS one"], [], "unexpected views|unexpected rules"),
    "missing table": (["DROP TABLE ticket_events"], [], "do not match"),
    "unknown revision": (["UPDATE alembic_version SET version_num = '9999'"], [], "unknown migration"),
    "extra column": (["ALTER TABLE users ADD COLUMN nickname text"], [], "differ from"),
    "extra grant": (["GRANT DELETE ON TABLE users TO nexora_test_app"], [], "DELETE on users"),
    "missing grant": (["REVOKE INSERT ON TABLE tickets FROM nexora_test_app"], [], "INSERT on tickets"),
    "version table grant": (["GRANT SELECT ON TABLE alembic_version TO nexora_test_app"], [],
                            "SELECT on alembic_version"),
    "trigger": (["CREATE FUNCTION public.f() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'",
                 "CREATE TRIGGER t BEFORE INSERT ON users FOR EACH ROW EXECUTE FUNCTION public.f()"], [],
                "unexpected triggers"),
}


def _refused_unchanged(server, statements, undo, message):
    server.run("nexora_e2e", *statements)
    try:
        before = support.relations(server)
        for action in (support.check, support.apply):
            with pytest.raises((preparation.PreparationRefused, GuardError), match=message):
                action(server, "e2e")
        assert support.relations(server) == before
    finally:
        if undo:
            server.run("postgres", *undo)


@pytest.mark.parametrize("case", ON_UNTOUCHED.values(), ids=ON_UNTOUCHED)
def test_anything_unexpected_in_an_untouched_database_stops(empty, case):
    _refused_unchanged(empty, *case)


@pytest.mark.parametrize("case", ON_PREPARED.values(), ids=ON_PREPARED)
def test_anything_unexpected_in_a_prepared_database_stops(prepared, case):
    _refused_unchanged(prepared, *case)


def test_nexora_test_is_not_a_target():
    assert {t.database for t in preparation.TARGETS.values()} == {"nexora_dev", "nexora_e2e"}


def test_the_application_role_cannot_prepare(empty):
    password = empty.passwords["nexora_test_app"]
    target = preparation.TARGETS["e2e"]
    engine = preparation.engine_for(target, target.app, password, support.where(empty), read_only=True)
    try:
        with engine.connect() as connection, pytest.raises(GuardError):
            preparation.inventory(connection, target)
    finally:
        engine.dispose()


def test_a_second_preparation_at_the_same_time_is_refused(empty):
    with empty.admin("nexora_e2e") as holder:
        holder.execute(f"SELECT pg_advisory_lock({preparation.PREPARE_LOCK_KEY})")
        with pytest.raises(preparation.PreparationRefused, match="Another preparation"):
            support.apply(empty, "e2e")
    assert support.relations(empty) == []


def test_a_change_between_check_and_apply_is_noticed(empty):
    assert state(empty) == preparation.EMPTY
    empty.run("nexora_e2e", "CREATE SCHEMA appeared_later")
    with pytest.raises(preparation.PreparationRefused, match="unexpected schemas"):
        support.apply(empty, "e2e")
    assert support.relations(empty) == []


def test_a_failed_migration_leaves_the_database_untouched(empty, monkeypatch):
    original, calls = op.create_index, []

    def fail_late(*args, **kwargs):
        calls.append(args)
        if len(calls) == 3:  # after users, sessions and the tickets table have been created
            raise RuntimeError("synthetic migration failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(op, "create_index", fail_late)
    with pytest.raises(RuntimeError, match="synthetic"):
        support.apply(empty, "e2e")
    assert len(calls) == 3
    assert support.relations(empty) == []


@pytest.mark.parametrize("failure", [
    preparation.ApplicationRoleUnverified("synthetic verification failure"),
    OSError("synthetic verification failure"),
    KeyboardInterrupt(),
], ids=["refused", "other error", "interrupt"])
def test_anything_failing_after_the_migration_is_reported_as_applied(empty, monkeypatch, failure):
    original, calls = preparation._verify_application_role, []

    def fail_after_the_migration(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:  # the first call is the one made before migrating
            raise failure
        return original(*args, **kwargs)

    monkeypatch.setattr(preparation, "_verify_application_role", fail_after_the_migration)
    with pytest.raises(preparation.VerificationFailed):
        support.apply(empty, "e2e")
    assert len(calls) == 2 and "users" in support.relations(empty)


# The command.


def command(monkeypatch, server, tmp_path, *arguments, typed="nexora_e2e", app_env="test",
            answers=None):
    where = support.where(server)
    for name in ("check", "apply"):
        original = getattr(preparation, name)
        if not isinstance(original, functools.partial):
            monkeypatch.setattr(preparation, name, functools.partial(original, server=where))
    owner, app = support.credentials(server, "e2e")
    answers = iter(answers or [owner, app])
    monkeypatch.setattr(prepare_database, "has_console", lambda: True)
    monkeypatch.setattr(prepare_database, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(prepare_database, "BACKEND", tmp_path)
    monkeypatch.setattr(builtins, "input", lambda prompt: typed)
    monkeypatch.setenv("APP_ENV", app_env)
    return prepare_database.main(["e2e", *arguments])


def written(tmp_path) -> str:
    path = tmp_path / "db-preparation-nexora_e2e.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_the_command_only_checks_by_default(empty, monkeypatch, tmp_path, capsys):
    assert command(monkeypatch, empty, tmp_path) == 0
    assert support.relations(empty) == []
    assert "result: nothing changed" in written(tmp_path)


def test_the_command_applies_after_confirmation_and_records_no_password(
    empty, monkeypatch, tmp_path, capsys
):
    assert command(monkeypatch, empty, tmp_path, "--apply") == 0
    assert command(monkeypatch, empty, tmp_path, "--apply") == 0
    assert "result: verified" in written(tmp_path)
    everything = written(tmp_path) + capsys.readouterr().out
    assert not any(password in everything for password in empty.passwords.values())
    monkeypatch.undo()  # the helpers below call the real functions again
    assert state(empty) == preparation.READY


def test_the_command_with_a_wrong_application_password_changes_nothing(
    empty, monkeypatch, tmp_path, capsys
):
    owner = empty.passwords["nexora_test_owner"]
    assert command(monkeypatch, empty, tmp_path, "--apply",
                   answers=[owner, "wrong-application-password"]) == 1
    output = capsys.readouterr().out
    assert "nothing changed" in output and "wrong-application-password" not in output
    assert support.relations(empty) == []


def test_a_result_file_that_cannot_be_written_does_not_hide_the_outcome(
    empty, monkeypatch, tmp_path, capsys
):
    assert command(monkeypatch, empty, tmp_path / "no-such-folder", "--apply") == 0
    output = capsys.readouterr().out
    assert "could not write" in output and "result: verified" in output and "Verified:" in output


@pytest.mark.parametrize("change", [{"typed": "yes"}, {"app_env": "development"}],
                         ids=["not confirmed", "wrong APP_ENV"])
def test_the_command_does_not_apply(empty, monkeypatch, tmp_path, capsys, change):
    assert command(monkeypatch, empty, tmp_path, "--apply", **change) == 2
    assert support.relations(empty) == []


# A failure while closing never replaces the outcome, and a commit is always disclosed.


def break_closing(monkeypatch, role, what, failure=OSError):
    """Make closing fail on the engines of one role, after the real close has happened.

    `what` is "connection" or "dispose". Returns the list of failures actually raised.
    """
    original, injected = preparation.engine_for, []

    def failing(real):
        def close():
            real()
            injected.append(what)
            raise failure("synthetic close failure")

        return close

    def engine_for(target, user, *args, **kwargs):
        engine = original(target, user, *args, **kwargs)
        if user != getattr(target, role):
            return engine
        if what == "dispose":
            engine.dispose = failing(engine.dispose)
        elif role == "owner":
            connect = engine.connect

            def connected():
                connection = connect()
                connection.close = failing(connection.close)
                return connection

            engine.connect = connected
        else:
            raw_connect = engine.raw_connection

            def raw_connected():
                raw = raw_connect()
                return SimpleNamespace(
                    driver_connection=raw.driver_connection, close=failing(raw.close))

            engine.raw_connection = raw_connected
        return engine

    monkeypatch.setattr(preparation, "engine_for", engine_for)
    return injected


CLOSING = [("owner", "connection"), ("owner", "dispose"), ("app", "connection"), ("app", "dispose")]
OWNER = CLOSING[:2]
COMMITTED_NOTE = "The migration IS COMMITTED"


def fail_verification_after_the_migration(monkeypatch):
    """The verification made after migrating runs, closes, and then reports a failure."""
    original, failed = preparation._verify_application_role, []

    def verify(*args, **kwargs):
        original(*args, **kwargs)
        if kwargs.get("committed"):
            failed.append(1)
            raise preparation.ApplicationRoleUnverified("synthetic verification failure")

    monkeypatch.setattr(preparation, "_verify_application_role", verify)
    return failed


@pytest.mark.parametrize("role, what", CLOSING)
def test_a_close_failure_does_not_fail_a_verified_migration(empty, monkeypatch, capsys, role, what):
    injected = break_closing(monkeypatch, role, what)
    before, after = support.apply(empty, "e2e")
    output = capsys.readouterr().out
    assert injected and (before.state, after.state) == (preparation.EMPTY, preparation.READY)
    assert COMMITTED_NOTE in output and "synthetic close failure" not in output
    assert "users" in support.relations(empty)


@pytest.mark.parametrize("role, what", OWNER)
def test_an_interrupt_while_closing_after_the_commit_keeps_the_outcome(
    empty, monkeypatch, capsys, role, what
):
    injected = break_closing(monkeypatch, role, what, support.Interrupt)
    assert support.apply(empty, "e2e")[1].state == preparation.READY
    assert injected and COMMITTED_NOTE in capsys.readouterr().out


@pytest.mark.parametrize("role, what", CLOSING)
def test_an_interrupt_while_closing_before_the_migration_still_stops(empty, monkeypatch, role, what):
    # The owner connection stays open through apply, so its earlier close is the check's.
    action = support.check if role == "owner" else support.apply
    injected = break_closing(monkeypatch, role, what, support.Interrupt)
    with pytest.raises(support.Interrupt):
        action(empty, "e2e")
    assert injected and support.relations(empty) == []


@pytest.mark.parametrize("failure", [OSError, support.Interrupt], ids=["error", "interrupt"])
@pytest.mark.parametrize("role, what", OWNER)
def test_a_close_failure_does_not_hide_a_failed_verification(
    empty, monkeypatch, capsys, role, what, failure
):
    failed = fail_verification_after_the_migration(monkeypatch)
    injected = break_closing(monkeypatch, role, what, failure)
    with pytest.raises(preparation.VerificationFailed, match="synthetic verification failure"):
        support.apply(empty, "e2e")
    assert injected and failed and COMMITTED_NOTE in capsys.readouterr().out


@pytest.mark.parametrize("role, what", CLOSING)
def test_a_close_failure_does_not_hide_a_refusal(empty, monkeypatch, capsys, role, what):
    owner, app = support.credentials(empty, "e2e")
    if role == "owner":
        empty.run("nexora_e2e", "CREATE SCHEMA extra")
        message = "unexpected schemas"
    else:
        app, message = "not-the-application-password", "could not sign in"
    injected = break_closing(monkeypatch, role, what)
    for action in (preparation.check, preparation.apply):
        with pytest.raises(preparation.PreparationRefused, match=message):
            action("e2e", owner, app, support.where(empty))
    # A sign-in that fails leaves no application connection to close, only the engine.
    assert bool(injected) is (role == "owner" or what == "dispose")
    assert COMMITTED_NOTE not in capsys.readouterr().out
    assert support.relations(empty) == []


@pytest.mark.parametrize("role, what", OWNER)
def test_a_close_failure_does_not_hide_a_failed_migration(empty, monkeypatch, capsys, role, what):
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic migration failure")

    monkeypatch.setattr(op, "create_index", fail)
    injected = break_closing(monkeypatch, role, what)
    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        support.apply(empty, "e2e")
    assert injected and COMMITTED_NOTE not in capsys.readouterr().out
    assert support.relations(empty) == []


@pytest.mark.parametrize("role, what", CLOSING)
def test_a_close_failure_on_a_prepared_database_claims_no_migration(
    prepared, monkeypatch, capsys, role, what
):
    injected = break_closing(monkeypatch, role, what)
    assert support.check(prepared, "e2e").state == preparation.READY
    assert support.apply(prepared, "e2e")[1].state == preparation.READY
    output = capsys.readouterr().out
    assert injected and "did not close cleanly" in output and COMMITTED_NOTE not in output


@pytest.mark.parametrize("verified", [True, False], ids=["verified", "not verified"])
def test_the_command_keeps_its_outcome_when_closing_fails(
    empty, monkeypatch, tmp_path, capsys, verified
):
    if not verified:
        fail_verification_after_the_migration(monkeypatch)
    injected = break_closing(monkeypatch, "owner", "dispose")
    assert command(monkeypatch, empty, tmp_path, "--apply") == (0 if verified else 3)
    output = capsys.readouterr().out
    assert injected and COMMITTED_NOTE in output and "Failed:" not in output
    assert ("result: verified" if verified else "verification FAILED") in written(tmp_path)
