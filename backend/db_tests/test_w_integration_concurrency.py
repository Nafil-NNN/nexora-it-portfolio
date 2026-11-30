"""Races with real requests on both sides, replacing earlier stand-ins.

A row is held by the test only to line requests up; every change is made by the application.
"""

import random
import time
from contextlib import contextmanager

import pytest
from sqlalchemy import select

from app.auth import sessions
from app.db.models import Session as UserSession
from app.db.models import Ticket, User
from db_tests import auth_support as a
from db_tests import integration_support as i
from db_tests import ticket_support as t


@pytest.fixture
def app(app_under_test):
    return app_under_test


@contextmanager
def user_gate(app, user_id):
    """Hold an account row. Requests that need it line up behind, in the order they arrive."""
    with app.state.db() as db, db.begin():
        sessions.lock_user(db, user_id, modify=True)
        yield


@contextmanager
def ticket_gate(app, ticket_id):
    with app.state.db() as db, db.begin():
        db.execute(select(Ticket.id).where(Ticket.id == ticket_id).with_for_update())
        yield


def removal(manager, user_id, kind):
    """A real revocation through the administrator endpoints."""
    path = f"/api/v1/users/{user_id}"
    if kind == "password-reset":
        return manager.http.post(f"{path}/reset-password", headers=manager.headers(),
                                 json={"temporary_password": "synthetic-temporary-9"})
    change = {"is_active": False} if kind == "deactivation" else {"role": "employee"}
    return manager.http.patch(path, json=change, headers=manager.headers())


REVOCATIONS = ["deactivation", "role-change", "password-reset"]


# The actor's own change against a real revocation of that actor.


@pytest.mark.parametrize("kind", REVOCATIONS)
def test_05_a_ticket_change_behind_a_real_revocation_is_401(app, kind):
    team = t.team(app)
    assert team.support.id < team.admin.id  # so the change waits before it locks its actor
    manager = t.person(app, "admin")
    ticket = team.ticket("open")
    with a.threads() as pool:
        with user_gate(app, team.support.id):
            changing = pool.submit(team.admin.assign, ticket["id"], team.support.id, 1)
            a.wait_until_blocked(app)
            revoked = pool.submit(removal, manager, team.admin.id, kind).result(timeout=4)
        response = changing.result(timeout=15)

    assert revoked.status_code in (200, 204), revoked.text
    assert (response.status_code, t.code(response)) == (401, "UNAUTHENTICATED")
    assert t.row(app, ticket["id"]).version == 1
    t.assert_history_is_consistent(app)


# Sign-in and sign-out against real revocations, in both orders.


@pytest.mark.parametrize("kind", ["deactivation", "password-reset"])
@pytest.mark.parametrize("first", ["revocation", "login"])
def test_06_login_and_a_real_revocation_leave_no_session(app, kind, first):
    manager = t.person(app, "admin")
    user_id, email = a.make_user(app)
    browser = a.client(app)
    with a.threads() as pool:
        with user_gate(app, user_id):
            if first == "revocation":
                revoking = pool.submit(removal, manager, user_id, kind)
                a.wait_until_blocked(app)
                login = pool.submit(a.post_login, browser, email)
            else:
                login = pool.submit(a.post_login, browser, email)
                a.wait_until_blocked(app)
                revoking = pool.submit(removal, manager, user_id, kind)
            a.wait_until_blocked(app, 2)
        revoked, signed_in = revoking.result(timeout=15), login.result(timeout=15)

    assert revoked.status_code in (200, 204), revoked.text
    assert signed_in.status_code == (401 if first == "revocation" else 200), signed_in.text
    assert a.session_rows(app, user_id) == []
    assert browser.get("/api/v1/auth/me").status_code == 401


@pytest.mark.parametrize("first", ["deactivation", "logout"])
def test_07_logout_and_a_real_deactivation_never_conflict(app, first):
    manager = t.person(app, "admin")
    person = t.person(app, "employee")
    with a.threads() as pool:
        with user_gate(app, person.id):
            if first == "deactivation":
                revoking = pool.submit(removal, manager, person.id, "deactivation")
                a.wait_until_blocked(app)
                leaving = pool.submit(person.browser.logout)
            else:
                leaving = pool.submit(person.browser.logout)
                a.wait_until_blocked(app)
                revoking = pool.submit(removal, manager, person.id, "deactivation")
            a.wait_until_blocked(app, 2)
        revoked, left = revoking.result(timeout=15), leaving.result(timeout=15)

    assert revoked.status_code == 200, revoked.text
    assert left.status_code == (401 if first == "deactivation" else 204), left.text
    assert a.session_rows(app, person.id) == []


# An account kept busy by one real request for longer than the lock timeout.


def test_17_logout_of_an_account_busy_with_a_real_change_times_out_and_can_be_retried(app):
    """The administrator has the lower id, so an assignment holds the actor while it waits first
    for the assignee and then for the ticket: two waits, each shorter than the lock timeout.
    """
    administrator = t.person(app, "admin")
    employee = t.person(app, "employee")
    support = t.person(app, "it_support")
    assert administrator.id < support.id
    ticket = employee.create().json()
    second_browser = a.client(app)
    second_browser.cookies.set(a.COOKIE, administrator.browser.cookie)

    def logout():
        started = time.monotonic()
        response = second_browser.post("/api/v1/auth/logout", headers=administrator.headers())
        return response, time.monotonic() - started

    with a.threads() as pool:
        with ticket_gate(app, ticket["id"]):
            with user_gate(app, support.id):
                changing = pool.submit(administrator.assign, ticket["id"], support.id, 1)
                a.wait_until_blocked(app)  # holds the actor, waits for the assignee
                leaving = pool.submit(logout)
                a.wait_until_blocked(app, 2)
                time.sleep(3)  # within the change's first lock wait
            a.wait_until_blocked(app, 2)  # now the change waits for the ticket
            busy, took = leaving.result(timeout=10)
        changed = changing.result(timeout=15)

    assert (busy.status_code, t.code(busy)) == (409, "CONCURRENT_UPDATE"), busy.text
    assert 4.5 <= took <= 7.5, took
    assert changed.status_code == 200, changed.text
    with app.state.db() as db, db.begin():
        assert db.execute(select(UserSession.id).where(UserSession.user_id == administrator.id)).first()
    assert logout()[0].status_code == 204
    assert administrator.http.get("/api/v1/auth/me").status_code == 401
    t.assert_history_is_consistent(app)


# Everything at once.


def test_mixed_work_across_all_modules_stays_consistent(app):
    admin = i.first_admin(app)
    employees = [i.onboard(app, admin, f"emp{n}@example.com", "employee") for n in range(2)]
    supports = [i.onboard(app, admin, f"sup{n}@example.com", "it_support") for n in range(3)]
    watcher = i.Visitor(app, admin.email)
    watcher.sign_in(i.ADMIN_PASSWORD)
    ticket_ids = [employees[n % 2].send("POST", "/tickets", t.GOOD, expect=201)["id"] for n in range(8)]
    allowed = {200, 201, 204, 401, 403, 404, 409, 422, 429}
    statuses: list[tuple[str, int, str]] = []

    def note(kind, response):
        code = response.json()["error"]["code"] if response.status_code >= 400 else ""
        statuses.append((kind, response.status_code, code))

    def ticket_work(seed):
        chooser = random.Random(seed)
        for _ in range(12):
            ticket_id = chooser.choice(ticket_ids)
            seen = watcher.http.get(f"/api/v1/tickets/{ticket_id}")
            note("read", seen)
            current = seen.json()
            if chooser.random() < 0.4:
                target = chooser.choice([None, *[s.id for s in supports]])
                note("assign", admin.http.put(
                    f"/api/v1/tickets/{ticket_id}/assignee", headers=admin.headers(),
                    json={"assignee_id": target, "version": current["version"]}))
            else:
                next_status = {"open": "in_progress", "in_progress": "resolved", "resolved": "in_progress",
                               "closed": "open"}[current["status"]]
                actor = chooser.choice([admin, *supports])
                note("status", actor.http.post(
                    f"/api/v1/tickets/{ticket_id}/status", headers=actor.headers(),
                    json={"status": next_status, "version": current["version"], "note": "Synthetic"}))

    def account_work():
        for person, change in [(supports[0], {"is_active": False}), (supports[1], {"role": "employee"})]:
            note("account", watcher.http.patch(
                f"/api/v1/users/{person.id}", json=change, headers=watcher.headers()))

    def reading_and_signing_in():
        visitor = i.Visitor(app, employees[1].email)
        for _ in range(6):
            note("login", visitor.sign_in(i.OWN))
            note("dashboard", visitor.http.get("/api/v1/dashboard"))
            note("list", visitor.http.get("/api/v1/tickets"))
            note("create", visitor.http.post("/api/v1/tickets", json=t.GOOD, headers=visitor.headers()))
            note("logout", visitor.http.post("/api/v1/auth/logout", headers=visitor.headers()))

    with a.threads(5) as pool:
        work = [pool.submit(ticket_work, 20261127), pool.submit(ticket_work, 11),
                pool.submit(account_work), pool.submit(reading_and_signing_in)]
        for job in work:
            job.result(timeout=90)

    unexpected = [s for s in statuses if s[1] not in allowed or s[2] == "CONCURRENT_UPDATE"]
    assert not unexpected, unexpected[:5]
    assert [s[1] for s in statuses if s[0] == "account"] == [200, 200]
    assert any(s[0] in ("assign", "status") and s[1] == 200 for s in statuses)
    assert admin.get("/dashboard") == i.stored_counts(app)
    for employee in employees:
        employee_view = i.Visitor(app, employee.email)
        employee_view.sign_in(i.OWN)
        assert employee_view.get("/dashboard") == i.stored_counts(app, requester=employee_view.id)
    assert supports[2].get("/dashboard") == i.stored_counts(app, assignee=supports[2].id)
    t.assert_history_is_consistent(app)
    with app.state.db() as db, db.begin():
        orphaned = db.execute(select(UserSession.id).join(User, User.id == UserSession.user_id)
                              .where(User.is_active.is_(False))).all()
    assert orphaned == []
