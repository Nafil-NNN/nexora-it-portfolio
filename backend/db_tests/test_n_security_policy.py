"""Audit records for administrator actions, through the API and the local commands."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.db.models import TicketEvent
from db_tests import auth_support as a
from db_tests import user_support as u

FIELDS = {"time", "source", "action", "outcome", "actor_id", "target_id", "reason"}


def records(app):
    directory = app.state.settings.audit_log_dir
    return [json.loads(line) for path in sorted(directory.glob("audit-*.jsonl"))
            for line in path.read_text(encoding="ascii").splitlines()]


def short(app, since=0):
    return [(r["action"], r["outcome"], r["actor_id"], r["target_id"], r["reason"])
            for r in records(app)[since:]]


@pytest.fixture
def setup(app_under_test):
    app = app_under_test
    admin_id, admin = u.admin(app)
    return app, admin_id, admin


def test_every_account_change_is_recorded_with_its_actor(setup):
    app, me, admin = setup
    new = u.create(admin, role="it_support").json()["id"]
    u.patch(admin, new, full_name="Renamed Person")
    u.patch(admin, new, role="employee")
    u.patch(admin, new, is_active=False)
    u.patch(admin, new, is_active=True, temporary_password=u.TEMPORARY)
    u.reset(admin, new, "synthetic-temporary-2")
    u.patch(admin, new, full_name="Renamed Person")  # changes nothing
    u.patch(admin, new, full_name="Third Name", role="admin")  # two kinds of change

    assert short(app) == [
        (action, outcome, me, new, None)
        for action, outcome in [
            ("user.create", "success"), ("user.update", "success"), ("user.role_change", "success"),
            ("user.deactivate", "success"), ("user.reactivate", "success"),
            ("user.password_reset", "success"), ("user.update", "unchanged"),
            ("user.update", "success"), ("user.role_change", "success"),
        ]
    ]
    for record in records(app):
        assert set(record) == FIELDS and record["source"] == "api" and record["time"].endswith("Z")


def test_reads_and_sign_in_are_not_recorded(setup):
    app, me, admin = setup
    admin.http.get(u.USERS)
    admin.http.get(f"{u.USERS}/{me}")
    admin.http.get(f"{u.USERS}/999999")
    admin.logout()

    assert records(app) == []


def test_refused_changes_are_recorded_with_a_reason_code(setup):
    app, me, admin = setup
    employee_id, email = a.make_user(app)
    employee = a.SignedIn(app, email)
    temp_id, temp_email = a.make_user(app, role="admin", must_change_password=True)
    temporary = a.SignedIn(app, temp_email)

    u.create(employee)
    u.patch(employee, me, role="employee")
    u.reset(temporary, me)
    admin.http.patch(f"{u.USERS}/{employee_id}", json={"full_name": "X"},
                     headers=admin.headers(**{"x-csrf-token": "wrong"}))
    admin.http.post(u.USERS, json={}, headers={"origin": "http://evil.example"})
    a.client(app).post(u.USERS, json={}, headers={"origin": a.ORIGIN})
    u.create(admin, full_name="")
    u.create(admin, email=email)
    u.patch(admin, me, is_active=False)
    u.reset(admin, me)
    u.patch(admin, 999999, full_name="X")
    u.patch(admin, employee_id, temporary_password=u.TEMPORARY)
    admin.http.post(u.USERS, content=b"{}", headers=admin.headers(**{"content-type": "text/plain"}))
    admin.http.delete(f"{u.USERS}/{employee_id}", headers=admin.headers())

    assert short(app) == [
        ("user.create", "refused", employee_id, None, "FORBIDDEN"),
        ("user.update", "refused", employee_id, me, "FORBIDDEN"),
        ("user.password_reset", "refused", temp_id, me, "PASSWORD_CHANGE_REQUIRED"),
        ("user.update", "refused", me, employee_id, "CSRF_FAILED"),
        ("user.create", "refused", None, None, "CSRF_FAILED"),
        ("user.create", "refused", None, None, "UNAUTHENTICATED"),
        ("user.create", "refused", me, None, "VALIDATION_ERROR"),
        ("user.create", "refused", me, None, "EMAIL_IN_USE"),
        ("user.update", "refused", me, me, "SELF_CHANGE_FORBIDDEN"),
        ("user.password_reset", "refused", me, me, "SELF_CHANGE_FORBIDDEN"),
        ("user.update", "refused", me, 999999, "NOT_FOUND"),
        ("user.update", "refused", me, employee_id, "VALIDATION_ERROR"),
        ("user.create", "refused", me, None, "UNSUPPORTED_MEDIA_TYPE"),
        ("user.update", "refused", None, employee_id, "METHOD_NOT_ALLOWED"),
    ]


def test_no_secret_or_personal_data_reaches_the_log(setup):
    app, _, admin = setup
    new = u.create(admin, email="private.person@example.com", full_name="Private Person").json()["id"]
    u.reset(admin, new, "synthetic-temporary-secret")
    u.patch(admin, new, full_name="Another Private Name")
    u.create(admin, email="private.person@example.com", temporary_password="refused-secret-value")
    u.create(admin, email="not an email", temporary_password="short-secret")

    written = "".join(p.read_text() for p in app.state.settings.audit_log_dir.iterdir())

    for forbidden in ["@", "example", "Private", "synthetic", "secret", "argon2", admin.cookie, admin.csrf,
                      u.TEMPORARY]:
        assert forbidden not in written, forbidden


def test_success_is_recorded_only_after_the_commit(setup):
    app, _, admin = setup
    target_id, _ = a.make_user(app)
    real, seen = app.state.audit, []

    class Checking:
        def record(self, action, outcome, **fields):
            if outcome == "success":  # a separate connection must already see the change
                seen.append(a.user_row(app, target_id).must_change_password)
            real.record(action, outcome, **fields)

    app.state.audit = Checking()
    assert u.reset(admin, target_id).status_code == 204
    app.state.audit = real

    assert seen == [True]


def test_a_rolled_back_change_is_recorded_as_failed_never_as_success(setup):
    app, me, admin = setup
    requester, _ = a.make_user(app)
    support, _ = a.make_user(app, role="it_support")
    ticket = u.make_ticket(app, requester, "in_progress", support)
    with app.state.db() as db, db.begin():  # the version the unassignment would write
        db.add(TicketEvent(ticket_id=ticket, actor_id=me, event_type="assigned", from_status="open",
                           to_status="open", to_assignee_id=support, ticket_version=2))

    assert u.patch(admin, support, is_active=False).status_code == 500

    assert short(app) == [("user.update", "failed", me, support, "INTERNAL_ERROR")]


def test_a_failed_audit_write_is_reported_and_the_change_stands(setup, caplog):
    app, me, admin = setup
    target_id, _ = a.make_user(app)
    blocker = app.state.settings.audit_log_dir.parent / "a-file"
    blocker.write_text("x", encoding="ascii")
    app.state.audit.directory = blocker / "audit"

    with caplog.at_level(logging.ERROR):
        response = u.reset(admin, target_id)

    assert response.status_code == 204 and a.user_row(app, target_id).must_change_password
    assert app.state.audit.failures == 1
    assert f"outcome=success actor_id={me} target_id={target_id}" in caplog.text
    assert u.TEMPORARY not in caplog.text


def test_the_application_refuses_to_start_without_a_writable_audit_log(db, clean_rows, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="ascii")
    with a.application(db, audit_log_dir=blocker / "audit") as app:
        with pytest.raises(OSError):
            with TestClient(app):
                pass


def run_command(monkeypatch, app, command, email, password, name="Synthetic Admin"):
    answers = iter([email, name])
    monkeypatch.setattr(cli, "has_console", lambda: True)
    monkeypatch.setattr(cli, "load_settings", lambda: app.state.settings)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(cli, "getpass", lambda _prompt: password)
    return cli.main([command])


def test_administrator_commands_are_recorded(app_under_test, monkeypatch, capsys):
    app = app_under_test
    email = "command.admin@example.com"

    assert run_command(monkeypatch, app, "create-admin", email, a.PASSWORD) == 0
    assert run_command(monkeypatch, app, "create-admin", "second@example.com", a.PASSWORD) == 1
    assert run_command(monkeypatch, app, "reset-admin-password", email, a.OTHER_PASSWORD) == 0

    first, second, third = records(app)
    new_id = first["target_id"]
    assert (first["source"], first["action"], first["outcome"], first["actor_id"]) == (
        "cli", "user.create", "success", None)
    assert (second["outcome"], second["reason"], second["target_id"]) == ("refused", "COMMAND_REFUSED", None)
    assert (third["action"], third["outcome"], third["target_id"]) == (
        "user.password_reset", "success", new_id)
    written = capsys.readouterr().out + "".join(
        p.read_text() for p in app.state.settings.audit_log_dir.iterdir())
    assert a.PASSWORD not in written and a.OTHER_PASSWORD not in written


def test_a_command_changes_nothing_if_it_cannot_be_recorded(app_under_test, monkeypatch, tmp_path):
    app = app_under_test
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="ascii")
    unwritable = app.state.settings.model_copy(update={"audit_log_dir": blocker / "audit"})
    monkeypatch.setattr(cli, "has_console", lambda: True)
    monkeypatch.setattr(cli, "load_settings", lambda: unwritable)

    assert cli.main(["create-admin"]) == 1
    assert u.count_users(app) == 0
