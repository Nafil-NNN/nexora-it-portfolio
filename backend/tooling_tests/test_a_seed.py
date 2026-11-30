"""The seed command: the savepoint technique with the real services, and its guards."""

import builtins
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import audit as audit_module
from app import seed, seed_data
from app.audit import AuditLog
from app.auth import service as auth_service
from app.auth.passwords import PasswordService
from app.config import AppEnv, Settings
from app.db.runtime import create_app_engine, session_factory
from app.main import create_app
from tooling_tests import cluster, support

STEPS = (
    ["account admin"]
    + [f"account {a.key}" for a in seed_data.ACCOUNTS if a.key != "admin"]
    + [f"ticket {n}" for n in range(1, len(seed_data.TICKETS) + 1)]
    + [f"deactivate {a.key}" for a in seed_data.ACCOUNTS if not a.active]
    + ["sign out"]
)
ACTIVE = [a for a in seed_data.ACCOUNTS if a.active]
ENGINE_FOR = seed.engine_for


def app_settings(server, audit_dir, database="nexora_e2e", role="nexora_test_app", app_env="test"):
    url = f"postgresql+psycopg://{role}:{server.passwords[role]}@{cluster.HOST}:{server.port}/{database}"
    return Settings(
        _env_file=None, app_env=app_env, database_url=url,
        allowed_origin="http://testserver", audit_log_dir=audit_dir,
    )


# The technique itself.


def test_nothing_is_visible_or_recorded_until_the_one_commit(engine, prepared, audit_dir):
    seen = []

    def step(name):
        seen.append((name, support.counts(prepared), support.audit_records(audit_dir)))

    result = support.run_seed(engine, audit_dir, step=step)

    assert [name for name, _, _ in seen] == STEPS
    # Another connection saw no row at any point, and no audit record was written early.
    assert all(c == support.EMPTY_COUNTS and records == [] for _, c, records in seen)
    assert (result.outcome, result.accounts, result.tickets, result.audit_failures) == (
        seed.SEEDED, 7, 24, 0)
    assert support.counts(prepared)["sessions"] == 0


def test_the_seeded_data_is_what_the_services_produce(engine, prepared, audit_dir):
    support.run_seed(engine, audit_dir)
    value = lambda query: prepared.value("nexora_e2e", query)

    assert support.counts(prepared)["users"] == 7
    assert support.counts(prepared)["tickets"] == 24
    # One event for every version, with no gap, and the last one matching the ticket.
    assert value(
        "SELECT count(*) FROM tickets t WHERE t.version <> (SELECT count(*) FROM ticket_events e"
        " WHERE e.ticket_id = t.id) OR t.version <> (SELECT max(ticket_version) FROM ticket_events e"
        " WHERE e.ticket_id = t.id)") == 0
    assert value("SELECT count(*) FROM users WHERE must_change_password AND role <> 'admin'") == 0
    assert value("SELECT count(*) FROM users WHERE failed_login_count <> 0 OR locked_until IS NOT NULL") == 0
    assert value(
        "SELECT count(*) FROM tickets t JOIN users u ON u.id = t.assignee_id"
        " WHERE NOT u.is_active AND t.status IN ('open', 'in_progress')") == 0
    assert value(
        "SELECT count(*) FROM tickets t JOIN users u ON u.id = t.assignee_id"
        " WHERE NOT u.is_active AND t.status = 'resolved'") == 1
    per_requester = "SELECT count(*) FROM tickets GROUP BY requester_id"
    per_priority = "SELECT count(*) FROM tickets GROUP BY priority"
    with prepared.admin("nexora_e2e") as connection:
        assert [r[0] for r in connection.execute(per_requester)] == [8, 8, 8]
        assert [r[0] for r in connection.execute(per_priority)] == [6, 6, 6, 6]

    records = support.audit_records(audit_dir)
    assert [r["action"] for r in records] == ["user.create"] * 7 + ["user.deactivate"]
    assert {(r["source"], r["outcome"]) for r in records} == {("cli", "success")}


def test_the_api_serves_the_seeded_data(engine, prepared, audit_dir):
    support.run_seed(engine, audit_dir)
    app = create_app(app_settings(prepared, audit_dir))
    try:
        def sign_in(email, password):
            http = TestClient(app, client=("testclient", 50000))
            response = http.post("/api/v1/auth/login", json={"email": email, "password": password},
                                 headers={"origin": "http://testserver"})
            return http, response

        http, response = sign_in(seed_data.ADMIN.email, support.PASSWORDS.admin)
        assert response.status_code == 200, response.text
        named = {"x-session-ref": response.json()["session_ref"]}
        assert http.get("/api/v1/dashboard", headers=named).json() == {
            "by_status": seed_data.EXPECTED_BY_STATUS, "total": 24,
            "unassigned": seed_data.EXPECTED_UNASSIGNED,
        }
        for account in ACTIVE[1:]:
            _, response = sign_in(account.email, support.PASSWORDS.demo)
            assert response.status_code == 200, (account.key, response.text)
            assert response.json()["user"]["must_change_password"] is False
        _, response = sign_in("lina.demo@example.com", support.PASSWORDS.demo)
        assert response.status_code == 401
    finally:
        app.state.engine.dispose()


def test_the_development_database_can_be_seeded(empty, audit_dir):
    support.apply(empty, "dev")
    built = seed.engine_for("dev", empty.passwords["nexora_app"], audit_dir,
                            host=cluster.HOST, port=empty.port)
    try:
        result = support.run_seed(built, audit_dir, AppEnv.DEVELOPMENT)
    finally:
        built.dispose()
    assert result.outcome == seed.SEEDED
    assert support.counts(empty, "nexora_dev")["tickets"] == 24


# All or nothing.


class Stop(Exception):
    pass


@pytest.mark.parametrize("failing", STEPS)
def test_a_failure_after_any_step_leaves_nothing(engine, prepared, audit_dir, failing):
    def step(name):
        if name == failing:
            raise Stop(name)

    with pytest.raises(Stop):
        support.run_seed(engine, audit_dir, step=step)
    assert support.counts(prepared) == support.EMPTY_COUNTS
    assert support.audit_records(audit_dir) == []


def test_a_seed_works_after_a_failed_one(engine, prepared, audit_dir):
    def step(name):
        if name == "ticket 20":
            raise Stop

    with pytest.raises(Stop):
        support.run_seed(engine, audit_dir, step=step)
    assert support.run_seed(engine, audit_dir).outcome == seed.SEEDED


def test_an_interrupt_leaves_nothing(engine, prepared, audit_dir):
    def step(name):
        if name == "ticket 5":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        support.run_seed(engine, audit_dir, step=step)
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_a_lost_connection_leaves_nothing(engine, prepared, audit_dir):
    def step(name):
        if name == "ticket 12":
            prepared.run("postgres", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                                     " WHERE datname = 'nexora_e2e' AND usename = 'nexora_test_app'")

    with pytest.raises(Exception) as caught:
        support.run_seed(engine, audit_dir, step=step)
    assert "terminat" in str(caught.value).lower() or "connection" in str(caught.value).lower()
    assert support.counts(prepared) == support.EMPTY_COUNTS
    assert support.audit_records(audit_dir) == []


def test_a_refusal_inside_a_service_leaves_nothing(engine, prepared, audit_dir, monkeypatch):
    """A duplicate address: the service turns the constraint error into its own refusal."""
    extra = seed_data.Account("copy", "aina.demo@example.com", "Copy Demo", "employee")
    monkeypatch.setattr(seed_data, "ACCOUNTS", (*seed_data.ACCOUNTS, extra))
    with pytest.raises(Exception) as caught:
        support.run_seed(engine, audit_dir)
    assert getattr(caught.value, "code", None) == "EMAIL_IN_USE", caught.value
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_a_database_refusal_on_the_last_ticket_leaves_nothing(engine, prepared, audit_dir, monkeypatch):
    broken = seed_data.DemoTicket("x", "too short a title", "low", "aina", "unassigned")
    monkeypatch.setattr(seed_data, "TICKETS", (*seed_data.TICKETS, broken))
    with pytest.raises(Exception, match="ck_tickets_title_length"):
        support.run_seed(engine, audit_dir)
    assert support.counts(prepared) == support.EMPTY_COUNTS


# What is already there.


def test_a_second_run_changes_nothing(engine, prepared, audit_dir, snapshot):
    support.run_seed(engine, audit_dir)
    before, records = snapshot(), support.audit_records(audit_dir)
    result = support.run_seed(engine, audit_dir)
    assert (result.outcome, result.further_tickets) == (seed.ALREADY_SEEDED, 0)
    assert snapshot() == before
    assert support.audit_records(audit_dir) == records


def test_tickets_added_by_using_the_demo_are_left_alone(engine, prepared, audit_dir, snapshot):
    support.run_seed(engine, audit_dir)
    prepared.run("nexora_e2e",
                 "INSERT INTO tickets (title, description, priority, requester_id)"
                 " SELECT 'Added while trying the demo', 'Synthetic description here.', 'low', id"
                 " FROM users WHERE email = 'ben.demo@example.com'")
    before = snapshot()
    result = support.run_seed(engine, audit_dir)
    assert (result.outcome, result.further_tickets) == (seed.ALREADY_SEEDED, 1)
    assert snapshot() == before


MIXED = {
    "extra account": "INSERT INTO users (email, full_name, password_hash, role)"
                     " VALUES ('extra@example.com', 'Extra', 'x', 'employee')",
    "changed role": "UPDATE users SET role = 'employee' WHERE email = 'farid.demo@example.com'",
    "changed name": "UPDATE users SET full_name = 'Someone' WHERE email = 'mei.demo@example.com'",
    "changed address": "UPDATE users SET email = 'moved@example.com' WHERE email = 'ben.demo@example.com'",
    "reactivated leaver": "UPDATE users SET is_active = true, deactivated_at = NULL"
                          " WHERE email = 'lina.demo@example.com'",
    "changed ticket": "UPDATE tickets SET title = 'Another title entirely' WHERE id = 1",
}


@pytest.mark.parametrize("change", MIXED.values(), ids=MIXED)
def test_a_mixed_database_is_refused_and_unchanged(engine, prepared, audit_dir, snapshot, change):
    support.run_seed(engine, audit_dir)
    prepared.run("nexora_e2e", change)
    before = snapshot()
    with pytest.raises(seed.SeedRefused, match="not the complete demo set"):
        support.run_seed(engine, audit_dir)
    assert snapshot() == before


def test_an_existing_administrator_is_refused_and_unchanged(engine, prepared, audit_dir, snapshot):
    auth_service.create_first_admin(
        session_factory(engine), PasswordService(), "someone@example.com", "Someone",
        "synthetic-password-here")
    before = snapshot()
    with pytest.raises(seed.SeedRefused, match="not the complete demo set"):
        support.run_seed(engine, audit_dir)
    assert snapshot() == before


# Concurrency.


def paused_seed(engine, audit_dir, pool):
    reached, go = threading.Event(), threading.Event()

    def step(name):
        if name == "account admin":
            reached.set()
            assert go.wait(30)

    running = pool.submit(support.run_seed, engine, audit_dir, step=step)
    assert reached.wait(30), running.exception(0) if running.done() else "not reached"
    return running, go


def test_a_second_seed_at_the_same_time_is_refused(engine, prepared, audit_dir):
    with ThreadPoolExecutor(1) as pool:
        first, go = paused_seed(engine, audit_dir, pool)
        try:
            with pytest.raises(seed.SeedRefused, match="Another seed is running"):
                support.run_seed(engine, audit_dir)
        finally:
            go.set()
        assert first.result(60).outcome == seed.SEEDED
    assert support.counts(prepared)["users"] == 7
    assert support.run_seed(engine, audit_dir).outcome == seed.ALREADY_SEEDED


def test_creating_an_administrator_meanwhile_waits_and_is_refused(engine, prepared, audit_dir):
    other = create_app_engine(app_settings(prepared, audit_dir))
    try:
        with ThreadPoolExecutor(2) as pool:
            first, go = paused_seed(engine, audit_dir, pool)
            second = pool.submit(
                auth_service.create_first_admin, session_factory(other), PasswordService(),
                "late@example.com", "Late", "synthetic-password-here")
            threading.Event().wait(1)
            assert not second.done(), "it did not wait for the seed"
            go.set()
            assert first.result(60).outcome == seed.SEEDED
            with pytest.raises(auth_service.AdminError, match="already exists"):
                second.result(60)
    finally:
        other.dispose()
    assert support.counts(prepared)["users"] == 7


# Audit log.


def test_an_unwritable_audit_log_stops_before_any_change(engine, prepared, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_bytes(b"x")
    with pytest.raises(OSError):
        support.run_seed(engine, blocker / "audit")
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_audit_failures_after_the_commit_are_reported_not_undone(engine, prepared, audit_dir, monkeypatch):
    def fail(*_):
        raise OSError("synthetic write failure")

    monkeypatch.setattr(audit_module, "_append", fail)
    result = support.run_seed(engine, audit_dir)
    assert (result.outcome, result.audit_failures) == (seed.SEEDED, 8)
    assert support.counts(prepared)["tickets"] == 24
    assert support.audit_records(audit_dir) == []


def test_an_unconfirmed_commit_is_not_called_a_rollback(engine, prepared, audit_dir):
    def step(name):
        if name == "sign out":  # the last step: the next thing is the commit
            prepared.run("postgres", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                                     " WHERE datname = 'nexora_e2e' AND usename = 'nexora_test_app'")

    with pytest.raises(seed.CommitUncertain, match="may or may not"):
        support.run_seed(engine, audit_dir, step=step)
    assert support.audit_records(audit_dir) == []


def test_an_interrupt_after_the_commit_says_the_data_is_committed(
    engine, prepared, audit_dir, monkeypatch
):
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(AuditLog, "record", interrupt)
    with pytest.raises(seed.CommittedNotRecorded, match="IS committed"):
        support.run_seed(engine, audit_dir)
    assert support.counts(prepared)["tickets"] == 24


@pytest.mark.parametrize("failure, code, words", [
    (seed.CommitUncertain(), 4, "may or may not"),
    (seed.CommittedNotRecorded(), 3, "IS committed"),
])
def test_the_command_never_claims_nothing_changed_then(
    prepared, audit_dir, monkeypatch, capsys, failure, code, words
):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(seed, "seed", fail)
    assert command(monkeypatch, prepared, audit_dir) == code
    output = capsys.readouterr().out
    assert words in output and "Nothing was changed" not in output


def failing_close(monkeypatch, failure):
    """Make closing the seed's connection fail. Patched before the run, because a `with` block
    looks the method up when it starts. Returns what was injected, to check that it happened.
    """
    from sqlalchemy.engine import Connection

    original, injected = Connection.__exit__, []

    def close_then_fail(self, *args):
        original(self, *args)
        injected.append(args[0])
        raise failure

    monkeypatch.setattr(Connection, "__exit__", close_then_fail)
    return injected


def test_a_connection_that_fails_to_close_after_the_commit_is_still_a_success(
    engine, prepared, audit_dir, monkeypatch, caplog
):
    injected = failing_close(monkeypatch, OSError("synthetic close failure"))
    result = support.run_seed(engine, audit_dir)
    assert injected == [None]  # once, with the block ending normally
    assert "did not close cleanly" in caplog.text
    assert (result.outcome, result.audit_failures) == (seed.SEEDED, 0)
    monkeypatch.undo()
    assert support.counts(prepared)["tickets"] == 24
    assert len(support.audit_records(audit_dir)) == 8


def test_an_interrupt_while_closing_says_the_data_is_committed(
    engine, prepared, audit_dir, monkeypatch
):
    injected = failing_close(monkeypatch, KeyboardInterrupt())
    with pytest.raises(seed.CommittedNotRecorded):
        support.run_seed(engine, audit_dir)
    assert injected == [None]
    monkeypatch.undo()
    assert support.counts(prepared)["tickets"] == 24


def test_a_close_failure_without_a_commit_is_not_hidden(engine, prepared, audit_dir, monkeypatch):
    injected = failing_close(monkeypatch, OSError("synthetic close failure"))

    def step(name):
        if name == "ticket 3":
            raise Stop

    with pytest.raises(OSError, match="synthetic close failure"):
        support.run_seed(engine, audit_dir, step=step)
    assert injected == [Stop]
    monkeypatch.undo()
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_the_command_succeeds_when_only_closing_the_engine_fails(
    prepared, audit_dir, monkeypatch, capsys, caplog
):
    from sqlalchemy import Engine

    calls = []

    def fail(self, *args, **kwargs):
        calls.append(1)
        raise OSError("synthetic dispose failure")

    monkeypatch.setattr(Engine, "dispose", fail)
    assert command(monkeypatch, prepared, audit_dir) == 0
    assert calls and "did not close cleanly" in caplog.text
    output = capsys.readouterr().out
    assert "Seeded 7 accounts" in output and "Nothing was changed" not in output
    monkeypatch.undo()
    assert support.counts(prepared)["tickets"] == 24


# Targets.


def test_nexora_test_is_refused_even_though_the_api_may_use_it(empty, audit_dir):
    # Migrate nexora_test with the project's guarded environment, then try to seed it.
    from db_tests import support as db_support
    from tooling import preparation

    owner = preparation.engine_for(
        preparation.Target(AppEnv.TEST, "nexora_test", "nexora_test_owner", "nexora_test_app", ()),
        "nexora_test_owner", empty.passwords["nexora_test_owner"], support.where(empty), read_only=False)
    db_support.alembic(owner, "upgrade", "head")
    owner.dispose()
    built = create_app_engine(app_settings(empty, audit_dir, "nexora_test"))
    try:
        with pytest.raises(seed.SeedRefused, match="not an allowed seed target"):
            support.run_seed(built, audit_dir)
    finally:
        built.dispose()
    assert support.counts(empty, "nexora_test") == support.EMPTY_COUNTS


def test_the_wrong_environment_is_refused(engine, prepared, audit_dir):
    for app_env in (AppEnv.DEVELOPMENT, AppEnv.PRODUCTION):
        with pytest.raises(seed.SeedRefused, match="not an allowed seed target"):
            support.run_seed(engine, audit_dir, app_env)
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_the_owner_role_is_refused_by_the_connection_guard(prepared, audit_dir):
    from sqlalchemy import create_engine

    # Bypasses the settings check on purpose, to reach the seed's own guard.
    url = (f"postgresql+psycopg://nexora_test_owner:{prepared.passwords['nexora_test_owner']}"
           f"@{cluster.HOST}:{prepared.port}/nexora_e2e")
    built = create_engine(url)
    try:
        with pytest.raises(seed.SeedRefused, match="not an allowed seed target"):
            support.run_seed(built, audit_dir)
    finally:
        built.dispose()
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_an_unprepared_database_is_refused(empty, audit_dir):
    built = seed.engine_for("e2e", empty.passwords["nexora_test_app"], audit_dir,
                            host=cluster.HOST, port=empty.port)
    try:
        with pytest.raises(seed.SeedRefused, match="not prepared"):
            support.run_seed(built, audit_dir)
    finally:
        built.dispose()
    assert support.relations(empty) == []


# The command.


def command(monkeypatch, server, audit_dir, *, typed="nexora_e2e", answers=None, app_env="test"):
    password = server.passwords["nexora_test_app"]
    admin, demo = support.PASSWORDS.admin, support.PASSWORDS.demo
    answers = iter(answers or [password, admin, demo, admin, demo])
    monkeypatch.setattr(seed, "engine_for", lambda target, pw, directory: ENGINE_FOR(
        target, pw, directory, host=cluster.HOST, port=server.port))
    monkeypatch.setattr(seed, "has_console", lambda: True)
    monkeypatch.setattr(seed, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(builtins, "input", lambda prompt: typed)
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("AUDIT_LOG_DIR", str(audit_dir))
    return seed.main(["e2e"])


def test_the_command_seeds_and_shows_no_password(prepared, audit_dir, monkeypatch, capsys):
    assert command(monkeypatch, prepared, audit_dir) == 0
    assert command(monkeypatch, prepared, audit_dir) == 0
    output = capsys.readouterr()
    assert "Seeded 7 accounts and 24 tickets" in output.out and "already there" in output.out
    secrets_used = (support.PASSWORDS.admin, support.PASSWORDS.demo,
                    prepared.passwords["nexora_test_app"])
    assert not any(s in output.out + output.err for s in secrets_used)


@pytest.mark.parametrize("change, code", [
    ({"typed": "yes"}, 2),
    ({"app_env": "development"}, 2),
    ({"answers": ["wrong-database-password", "a-long-password-1", "a-long-password-2",
                  "a-long-password-1", "a-long-password-2"]}, 1),
    ({"answers": ["x", "short", "a-long-password-2", "short", "a-long-password-2"]}, 1),
    ({"answers": ["x", "the-same-password", "the-same-password",
                  "the-same-password", "the-same-password"]}, 1),
    ({"answers": ["x", "a-long-password-1", "a-long-password-2", "different-from-it", "y"]}, 1),
], ids=["not confirmed", "wrong APP_ENV", "wrong database password", "short", "equal", "mistyped"])
def test_the_command_stops_without_changes(prepared, audit_dir, monkeypatch, capsys, change, code):
    assert command(monkeypatch, prepared, audit_dir, **change) == code
    assert support.counts(prepared) == support.EMPTY_COUNTS
    assert "a-long-password" not in capsys.readouterr().out
