"""Dashboard counts through the real API: accuracy, scope, access and consistency.

Expected numbers are worked out here from the raw rows, not with the application's own filter.
"""

import random
from collections import Counter

import pytest
from sqlalchemy import event, select

from app.db.models import Ticket
from db_tests import auth_support as a
from db_tests import ticket_support as t

PATH = "/api/v1/dashboard"
STATUSES = ("open", "in_progress", "resolved", "closed")


@pytest.fixture
def team(app_under_test):
    return t.team(app_under_test)


def dashboard(person) -> dict:
    response = person.http.get(PATH)
    assert response.status_code == 200, response.text
    return response.json()


def expected(app, role: str, user_id: int) -> dict:
    with app.state.db() as db, db.begin():
        rows = db.execute(select(Ticket.status, Ticket.requester_id, Ticket.assignee_id)).all()
    mine = [r for r in rows
            if role == "admin"
            or (role == "it_support" and r.assignee_id == user_id)
            or (role == "employee" and r.requester_id == user_id)]
    counted = Counter(r.status for r in mine)
    result = {"by_status": {s: counted[s] for s in STATUSES}, "total": len(mine)}
    if role == "admin":
        result["unassigned"] = sum(r.status == "open" and r.assignee_id is None for r in mine)
    return result


def counts(open=0, in_progress=0, resolved=0, closed=0, unassigned=None) -> dict:
    by_status = {"open": open, "in_progress": in_progress, "resolved": resolved, "closed": closed}
    result = {"by_status": by_status, "total": sum(by_status.values())}
    return result if unassigned is None else result | {"unassigned": unassigned}


def patch_user(team, user_id, **body):
    response = team.admin.http.patch(f"/api/v1/users/{user_id}", json=body, headers=team.admin.headers())
    assert response.status_code == 200, response.text


def again(team, person):
    """The same account, signed in again."""
    return t.Person(person.id, person.email, a.SignedIn(team.app, person.email))


def mixed(team):
    """Two employees and two support users, with tickets in every state."""
    app = team.app
    other = t.Team(app, t.person(app, "employee"), t.person(app, "it_support"), team.admin)
    # First employee, first support user.
    for status in ("open", "in_progress", "in_progress", "resolved", "closed"):
        team.ticket(status)
    team.ticket("open", assigned=True)
    # Second employee, second support user.
    for status in ("open", "open", "open", "resolved", "closed", "closed"):
        other.ticket(status)
    # Cancelled before anyone was assigned: closed, no assignee, so not "unassigned".
    cancelled = other.ticket("open")
    t.ok(team.admin.status(cancelled["id"], "closed", cancelled["version"], "Synthetic cancel"))
    # Reopened from closed: open again without an assignee.
    reopened = team.ticket("closed")
    t.ok(team.admin.status(reopened["id"], "open", reopened["version"], "Synthetic reopen"))
    return other


# Counts.


@pytest.mark.parametrize("role", ["employee", "support", "admin"])
def test_with_no_tickets_every_count_is_zero(team, role):
    assert dashboard(getattr(team, role)) == counts(unassigned=0 if role == "admin" else None)


def test_each_viewer_gets_exactly_their_own_counts(team):
    other = mixed(team)

    assert dashboard(team.employee) == counts(open=3, in_progress=2, resolved=1, closed=1)
    assert dashboard(other.employee) == counts(open=3, resolved=1, closed=3)
    assert dashboard(team.support) == counts(open=1, in_progress=2, resolved=1, closed=1)
    assert dashboard(other.support) == counts(resolved=1, closed=2)
    assert dashboard(team.admin) == counts(open=6, in_progress=2, resolved=2, closed=4, unassigned=5)


def test_counts_equal_direct_queries_and_the_ticket_lists(team):
    other = mixed(team)
    viewers = [(team.employee, "employee"), (other.employee, "employee"), (team.support, "it_support"),
               (other.support, "it_support"), (team.admin, "admin"),
               (t.person(team.app, "employee"), "employee"), (t.person(team.app, "it_support"), "it_support"),
               (t.person(team.app, "admin"), "admin")]

    for person, role in viewers:
        seen = dashboard(person)
        assert seen == expected(team.app, role, person.id), role
        assert seen["total"] == person.listing().json()["total"]
        for status in STATUSES:
            assert seen["by_status"][status] == person.listing(f"?status={status}").json()["total"]


def test_counts_follow_each_change(team):
    ticket = team.ticket("open")
    assert dashboard(team.admin) == counts(open=1, unassigned=1)
    assert dashboard(team.support) == counts()

    current = t.ok(team.admin.assign(ticket["id"], team.support.id, 1))
    assert dashboard(team.admin) == counts(open=1, unassigned=0)
    assert dashboard(team.support) == counts(open=1)

    for status, note in (("in_progress", None), ("resolved", "Fixed"), ("closed", None)):
        current = t.ok(team.admin.status(ticket["id"], status, current["version"], note))
        assert dashboard(team.employee) == counts(**{status: 1})
        assert dashboard(team.support) == counts(**{status: 1})
        assert dashboard(team.admin) == counts(**{status: 1}, unassigned=0)


def test_scope_follows_the_account_through_role_and_active_changes(team):
    for status in ("open", "in_progress", "resolved", "closed"):
        team.ticket(status, assigned=True)
    patch_user(team, team.support.id, is_active=False)

    assert team.support.http.get(PATH).status_code == 401
    assert dashboard(team.admin) == counts(open=2, resolved=1, closed=1, unassigned=2)

    patch_user(team, team.support.id, is_active=True, temporary_password="synthetic-temporary-9")
    patch_user(team, team.support.id, role="employee")
    a.execute(team.app, "UPDATE users SET must_change_password = false WHERE id = :i", i=team.support.id)
    a.execute(team.app, "UPDATE users SET password_hash = (SELECT password_hash FROM users WHERE id = :a)"
                        " WHERE id = :i", a=team.admin.id, i=team.support.id)
    assert dashboard(again(team, team.support)) == counts()  # an employee who requested nothing

    patch_user(team, team.support.id, role="it_support")
    assert dashboard(again(team, team.support)) == counts(resolved=1, closed=1)

    # A requester who becomes support no longer counts what they requested.
    patch_user(team, team.employee.id, role="it_support")
    assert dashboard(again(team, team.employee)) == counts()
    patch_user(team, team.employee.id, role="admin")
    assert dashboard(again(team, team.employee)) == counts(open=2, resolved=1, closed=1, unassigned=2)


# Access and isolation.


@pytest.mark.parametrize("query", ["?requester_id={employee}", "?assignee_id={support}", "?role=admin",
                                   "?status=open", "?page=2", "?scope=all"])
def test_parameters_cannot_change_the_scope(team, query):
    other = mixed(team)
    nobody = t.person(team.app, "employee")
    url = PATH + query.format(employee=other.employee.id, support=other.support.id)

    for person in (nobody, team.employee, team.support):
        assert person.http.get(url).json() == dashboard(person)
    assert "unassigned" not in nobody.http.get(url).json()


def test_the_response_holds_counts_and_nothing_else(team):
    mixed(team)

    for person in (team.employee, team.support, team.admin):
        response = person.http.get(PATH)
        keys = {"by_status", "total"} | ({"unassigned"} if person is team.admin else set())
        assert set(response.json()) == keys
        assert response.headers["cache-control"] == "no-store"
        assert "Synthetic" not in response.text and "@" not in response.text


@pytest.mark.parametrize("role", ["employee", "it_support", "admin"])
def test_a_temporary_password_blocks_the_dashboard(team, role):
    person = t.person(team.app, role, must_change_password=True)

    response = person.http.get(PATH)

    assert (response.status_code, t.code(response)) == (403, "PASSWORD_CHANGE_REQUIRED")


@pytest.mark.parametrize("ending", ["anonymous", "logout", "expired", "deactivated"])
def test_without_a_live_session_it_is_401(team, ending):
    person = t.person(team.app, "employee")
    http = person.http
    if ending == "anonymous":
        http = a.client(team.app)
    elif ending == "logout":
        cookie = person.browser.cookie
        assert person.browser.logout().status_code == 204
        http = a.client(team.app)
        http.cookies.set(a.COOKIE, cookie)
    elif ending == "expired":
        a.age_session(team.app, person.browser.token_hash, created=30_000, seen=100, expires_in=-1)
    else:
        patch_user(team, person.id, is_active=False)

    # The ended session's own reference: the refusal is for the session, not for a missing header.
    response = http.get(PATH, headers={"x-session-ref": person.browser.ref})

    assert (response.status_code, t.code(response)) == (401, "UNAUTHENTICATED")


def test_reading_it_changes_no_ticket(team):
    mixed(team)
    before = t.counts(team.app), t.events(team.app)

    for _ in range(3):
        dashboard(team.admin)

    assert (t.counts(team.app), t.events(team.app)) == before


# Consistency.


def test_every_number_comes_from_one_statement(team):
    mixed(team)
    statements = []

    def watch(_connection, _cursor, statement, *_):
        if "tickets" in statement:
            statements.append(statement)

    event.listen(team.app.state.engine, "before_cursor_execute", watch)
    try:
        for person in (team.employee, team.support, team.admin):
            statements.clear()
            dashboard(person)
            assert len(statements) == 1, statements
            assert "GROUP BY" in statements[0] and "FOR " not in statements[0]
    finally:
        event.remove(team.app.state.engine, "before_cursor_execute", watch)


def test_uncommitted_changes_are_not_counted_and_do_not_block(team):
    ticket = team.ticket("open")
    team.ticket("open")
    with a.threads() as pool:
        with team.app.state.db() as db, db.begin():
            row = db.execute(select(Ticket).where(Ticket.id == ticket["id"]).with_for_update()).scalar_one()
            row.status, row.closed_at = "closed", row.updated_at
            db.flush()
            during = pool.submit(dashboard, team.admin).result(timeout=3)  # shorter than any lock wait
        after = dashboard(team.admin)

    assert during == counts(open=2, unassigned=2)
    assert after == counts(open=1, closed=1, unassigned=1)


def test_the_total_stays_right_while_tickets_change(team):
    app = team.app
    second = t.person(app, "admin")
    tickets = [team.ticket("open", assigned=index % 2 == 0) for index in range(12)]
    total = len(tickets)

    def churn(seed):
        chooser = random.Random(seed)
        done = 0
        for _ in range(15):
            current = second.get(chooser.choice(tickets)["id"]).json()
            if current["status"] == "open":
                if current["assignee"] is None:
                    response = second.assign(current["id"], team.support.id, current["version"])
                elif chooser.random() < 0.5:
                    response = second.assign(current["id"], None, current["version"])
                else:
                    response = second.status(current["id"], "in_progress", current["version"])
            else:
                target, note = {"in_progress": ("resolved", "Done"), "resolved": ("closed", None),
                                "closed": ("open", "Again")}[current["status"]]
                response = second.status(current["id"], target, current["version"], note)
            assert response.status_code in (200, 409), response.text
            done += response.status_code == 200
        return done

    with a.threads(4) as pool:
        writers = [pool.submit(churn, seed) for seed in (20261127, 7, 99)]
        seen = []
        while len(seen) < 20 or not all(w.done() for w in writers):
            seen.append(dashboard(team.admin))
        changes = sum(w.result(timeout=60) for w in writers)

    assert changes > 0
    for snapshot in seen:
        assert snapshot["total"] == sum(snapshot["by_status"].values()) == total, snapshot
        assert 0 <= snapshot["unassigned"] <= snapshot["by_status"]["open"], snapshot
    assert dashboard(team.admin) == expected(app, "admin", team.admin.id)
    t.assert_history_is_consistent(app)
