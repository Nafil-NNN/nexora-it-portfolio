"""Whole journeys across modules, through the HTTP API only (E2E-1 to E2E-3 at API level).

History is read from the database because there is no history endpoint.
"""

import pytest

from app.auth import service
from app.main import create_app
from db_tests import auth_support as a
from db_tests import integration_support as i
from db_tests import ticket_support as t

TICKET = {"title": "Laptop cannot join Wi-Fi", "description": "Demo: fails after restart.",
          "priority": "medium"}


@pytest.fixture
def app(app_under_test):
    return app_under_test


def counts(open=0, in_progress=0, resolved=0, closed=0, unassigned=None) -> dict:
    by_status = {"open": open, "in_progress": in_progress, "resolved": resolved, "closed": closed}
    result = {"by_status": by_status, "total": sum(by_status.values())}
    return result if unassigned is None else result | {"unassigned": unassigned}


def assert_dashboards(app, admin, employee, support) -> None:
    assert admin.get("/dashboard") == i.stored_counts(app)
    assert employee.get("/dashboard") == i.stored_counts(app, requester=employee.id)
    assert support.get("/dashboard") == i.stored_counts(app, assignee=support.id)


def test_e2e_1_from_first_administrator_to_a_closed_ticket(app):
    admin = i.first_admin(app)
    with pytest.raises(service.AdminError, match="already exists"):
        service.create_first_admin(app.state.db, app.state.passwords, "second@example.com",
                                   "Synthetic Second", i.ADMIN_PASSWORD)
    employee = i.onboard(app, admin, "employee@example.com", "employee")
    support = i.onboard(app, admin, "support@example.com", "it_support")

    # Employee creates.
    ticket = employee.send("POST", "/tickets", TICKET, expect=201)
    path = f"/tickets/{ticket['id']}"
    assert (ticket["status"], ticket["version"], ticket["assignee"]) == ("open", 1, None)
    assert admin.get("/dashboard") == counts(open=1, unassigned=1)
    assert employee.get("/dashboard") == counts(open=1)
    assert support.get("/dashboard") == counts()
    support.get(path, expect=404)

    def step(actor, status, note=None):
        nonlocal ticket
        ticket = actor.send("POST", f"{path}/status",
                            {"status": status, "version": ticket["version"], "note": note})
        assert_dashboards(app, admin, employee, support)

    def assign(assignee_id):
        nonlocal ticket
        ticket = admin.send("PUT", f"{path}/assignee",
                            {"assignee_id": assignee_id, "version": ticket["version"]})
        assert_dashboards(app, admin, employee, support)

    assign(support.id)  # 2
    step(support, "in_progress")  # 3
    step(support, "resolved", "Driver updated")  # 4
    step(support, "in_progress", "Failed again")  # 5
    step(support, "resolved", "Adapter replaced")  # 6
    step(admin, "closed")  # 7
    assert employee.get(path)["closed_at"] is not None
    step(admin, "open", "Came back")  # 8: clears the assignee
    support.get(path, expect=404)
    assert admin.get("/dashboard") == counts(open=1, unassigned=1)
    assign(support.id)  # 9
    step(support, "in_progress")  # 10
    assign(None)  # 11: back to the queue
    step(admin, "closed", "Duplicate report")  # 12

    e, s, m = employee.id, support.id, admin.id
    assert i.history(app, ticket["id"]) == [
        (1, "created", None, "open", None, None, e),
        (2, "assigned", "open", "open", None, s, m),
        (3, "status_changed", "open", "in_progress", s, s, s),
        (4, "status_changed", "in_progress", "resolved", s, s, s),
        (5, "status_changed", "resolved", "in_progress", s, s, s),
        (6, "status_changed", "in_progress", "resolved", s, s, s),
        (7, "status_changed", "resolved", "closed", s, s, m),
        (8, "status_changed", "closed", "open", s, None, m),
        (9, "assigned", "open", "open", None, s, m),
        (10, "status_changed", "open", "in_progress", s, s, s),
        (11, "unassigned", "in_progress", "open", s, None, m),
        (12, "status_changed", "open", "closed", None, None, m),
    ]
    assert ticket["version"] == 12
    t.assert_history_is_consistent(app)

    # It persists: a new application process reads the same data and honours the same sessions.
    restarted = create_app(app.state.settings)
    try:
        http = a.client(restarted)
        http.cookies.set(a.COOKIE, employee.http.cookies[a.COOKIE])
        http.headers["x-session-ref"] = employee.ref
        assert http.get(f"/api/v1{path}").json() == employee.get(path)
        assert http.get("/api/v1/dashboard").json() == counts(closed=1)
    finally:
        restarted.state.engine.dispose()

    # Only account changes are in the audit log, never ticket work.
    assert [(r["action"], r["outcome"]) for r in i.audit_records(app)] == [("user.create", "success")] * 2


def test_e2e_2_an_employee_reaches_no_administration_and_no_other_ticket(app):
    admin = i.first_admin(app)
    owner = i.onboard(app, admin, "owner@example.com", "employee")
    intruder = i.onboard(app, admin, "intruder@example.com", "employee")
    ticket = owner.send("POST", "/tickets", TICKET, expect=201)
    path = f"/tickets/{ticket['id']}"

    for method, url, body in [
        ("GET", "/users", None), ("GET", f"/users/{owner.id}", None),
        ("POST", "/users", {"email": "x@example.com", "full_name": "X", "role": "admin",
                            "temporary_password": i.TEMPORARY}),
        ("PATCH", f"/users/{intruder.id}", {"role": "admin"}),
        ("POST", f"/users/{owner.id}/reset-password", {"temporary_password": i.TEMPORARY}),
        ("PUT", f"{path}/assignee", {"assignee_id": intruder.id, "version": 1}),
        ("POST", f"{path}/status", {"status": "closed", "version": 1, "note": "No"}),
    ]:
        assert intruder.send(method, url, body, expect=403)["error"]["code"] == "FORBIDDEN", url

    assert intruder.get(path, expect=404) == intruder.get("/tickets/999999", expect=404)
    assert intruder.get("/tickets")["total"] == 0
    assert intruder.get("/dashboard") == counts()
    assert admin.get(f"/users/{intruder.id}")["role"] == "employee"
    assert i.history(app, ticket["id"]) == [(1, "created", None, "open", None, None, owner.id)]


def test_e2e_3_forced_password_change_then_deactivation_ends_access(app):
    admin = i.first_admin(app)
    i.new_account(admin, "new@example.com", "it_support")
    first, second = i.Visitor(app, "new@example.com"), i.Visitor(app, "new@example.com")
    first.sign_in(i.TEMPORARY)
    second.sign_in(i.TEMPORARY)
    user_id = first.id
    assert first.user["must_change_password"] is True
    for url in ("/tickets", "/tickets/1", "/dashboard", "/users"):
        assert first.get(url, expect=403)["error"]["code"] == "PASSWORD_CHANGE_REQUIRED", url
    first.get("/auth/me")
    old_cookie = first.http.cookies[a.COOKIE]

    first.change_password(i.TEMPORARY, i.OWN)

    assert first.http.cookies[a.COOKIE] != old_cookie
    assert first.get("/dashboard") == counts()
    second.get("/auth/me", expect=401)  # every other session ends with the change
    i.Visitor(app, "new@example.com").sign_in(i.TEMPORARY, expect=401)

    admin.send("PATCH", f"/users/{user_id}", {"is_active": False})
    first.get("/auth/me", expect=401)
    first.get("/dashboard", expect=401)
    i.Visitor(app, "new@example.com").sign_in(i.OWN, expect=401)

    admin.send("PATCH", f"/users/{user_id}", {"is_active": True, "temporary_password": i.TEMPORARY})
    first.get("/auth/me", expect=401)  # reactivation does not revive old sessions
    again = i.Visitor(app, "new@example.com")
    again.sign_in(i.TEMPORARY)
    assert again.user["must_change_password"] is True
    again.get("/dashboard", expect=403)


def test_lockout_reset_and_forced_change_keep_the_users_tickets(app):
    admin = i.first_admin(app)
    employee = i.onboard(app, admin, "locked@example.com", "employee")
    ticket = employee.send("POST", "/tickets", TICKET, expect=201)
    stranger = i.Visitor(app, "locked@example.com")
    for _ in range(5):
        stranger.sign_in("wrong-password-123", expect=401)
    stranger.sign_in(i.OWN, expect=401)  # locked, though the password is right
    employee.get("/tickets")  # a lock stops new sign-ins, not the existing session

    admin.send("POST", f"/users/{employee.id}/reset-password",
               {"temporary_password": i.TEMPORARY}, expect=204)

    employee.get("/tickets", expect=401)
    back = i.Visitor(app, "locked@example.com")
    back.sign_in(i.TEMPORARY)
    back.get(f"/tickets/{ticket['id']}", expect=403)
    back.change_password(i.TEMPORARY, i.OWN + "-new")
    assert back.get(f"/tickets/{ticket['id']}")["id"] == ticket["id"]
    back.logout()
    back.get("/auth/me", expect=401)


@pytest.mark.parametrize("change", [{"role": "employee"}, {"is_active": False}], ids=["role", "deactivation"])
def test_losing_it_support_moves_work_to_the_queue_everywhere(app, change):
    admin = i.first_admin(app)
    employee = i.onboard(app, admin, "asker@example.com", "employee")
    support = i.onboard(app, admin, "leaving@example.com", "it_support")
    tickets = {}
    for status in ("open", "in_progress", "resolved", "closed"):
        ticket = employee.send("POST", "/tickets", TICKET, expect=201)
        path = f"/tickets/{ticket['id']}"
        ticket = admin.send("PUT", f"{path}/assignee", {"assignee_id": support.id, "version": 1})
        for step in {"open": [], "in_progress": ["in_progress"], "resolved": ["in_progress", "resolved"],
                     "closed": ["in_progress", "resolved", "closed"]}[status]:
            ticket = admin.send("POST", f"{path}/status",
                                {"status": step, "version": ticket["version"], "note": "Synthetic"})
        tickets[status] = ticket

    admin.send("PATCH", f"/users/{support.id}", change)

    support.get("/dashboard", expect=401)
    for status, ticket in tickets.items():
        seen = admin.get(f"/tickets/{ticket['id']}")
        if status in ("open", "in_progress"):
            assert (seen["status"], seen["assignee"]) == ("open", None)
            assert seen["version"] == ticket["version"] + 1
            assert i.history(app, ticket["id"])[-1][1:4] == ("unassigned", status, "open")
        else:
            assert (seen["status"], seen["assignee"]["id"]) == (status, support.id)
            assert seen["version"] == ticket["version"]
    assert admin.get("/dashboard") == counts(open=2, resolved=1, closed=1, unassigned=2)
    assert employee.get("/dashboard") == counts(open=2, resolved=1, closed=1)
    t.assert_history_is_consistent(app)
