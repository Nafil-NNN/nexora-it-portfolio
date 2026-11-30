"""Ticket policies through the real API: creation limit, own tickets and visible text."""

import pytest

from app.auth.rate_limit import RateLimits
from app.tickets import service
from db_tests import auth_support as a
from db_tests import ticket_support as t


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def team(app_under_test):
    return t.team(app_under_test)


@pytest.fixture
def limited(db, clean_rows):
    """The default ticket limits, with a clock the test moves."""
    with a.application(db, **a.default_limits()) as app:
        assert app.state.limits.tickets.rules == ((10, 600), (50, 86400))
        clock = Clock()
        app.state.limits = RateLimits(login_per_ip=100_000, login_global=100_000, clock=clock)
        yield t.team(app), clock


def refused_with(response) -> int:
    assert response.status_code == 429, response.text
    assert t.code(response) == "RATE_LIMITED"
    return int(response.headers["retry-after"])


# The creation limit.


def test_the_eleventh_ticket_in_ten_minutes_is_429_and_writes_nothing(limited):
    team, clock = limited
    assert [team.employee.create().status_code for _ in range(10)] == [201] * 10
    counts = t.counts(team.app)

    assert refused_with(team.employee.create()) == 600
    clock.now += 599
    assert refused_with(team.employee.create()) == 1
    assert t.counts(team.app) == counts
    clock.now += 1
    assert team.employee.create().status_code == 201


def test_the_fifty_first_ticket_in_a_day_is_429(limited):
    team, clock = limited
    for _ in range(5):
        assert [team.employee.create().status_code for _ in range(10)] == [201] * 10
        clock.now += 600

    assert refused_with(team.employee.create()) == 86400 - 3000
    clock.now += 86400 - 3000
    assert team.employee.create().status_code == 201
    assert t.counts(team.app) == (51, 51)


def test_one_employee_at_the_limit_affects_nothing_else(limited):
    team, _ = limited
    other = t.person(team.app, "employee")
    for _ in range(10):
        team.employee.create()
    refused_with(team.employee.create())

    assert other.create().status_code == 201
    assert team.employee.listing().json()["total"] == 10  # reading is not limited
    assert a.SignedIn(team.app, team.employee.email).me().status_code == 200  # nor is signing in
    again = t.Person(team.employee.id, team.employee.email, a.SignedIn(team.app, team.employee.email))
    refused_with(again.create())  # counted per account, not per session


def test_only_created_tickets_are_counted(limited, monkeypatch):
    team, _ = limited
    for _ in range(15):
        assert team.employee.create(title="x").status_code == 422
        assert team.employee.http.post(t.TICKETS, json=t.GOOD).status_code == 403  # no Origin
        assert team.admin.create().status_code == 403

    def broken(*_args):
        raise RuntimeError("synthetic failure before the commit")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_read", broken)
        for _ in range(15):
            assert team.employee.create().status_code == 500

    assert t.counts(team.app) == (0, 0)
    assert [team.employee.create().status_code for _ in range(10)] == [201] * 10
    refused_with(team.employee.create())


def test_parallel_creations_cannot_pass_the_limit(limited):
    team, _ = limited
    clients = []
    for _ in range(30):
        http = a.client(team.app)
        http.cookies.set(a.COOKIE, team.employee.browser.cookie)
        clients.append(http)

    with a.threads(8) as pool:
        responses = list(pool.map(
            lambda http: http.post(t.TICKETS, json=t.GOOD, headers=team.employee.headers()), clients))

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [201] * 10 + [429] * 20, statuses
    assert t.counts(team.app) == (10, 10)
    t.assert_history_is_consistent(team.app)


def test_the_configured_limits_reach_the_application(db, clean_rows):
    with a.application(db, rate_limit_tickets_short=2, rate_limit_tickets_daily=3) as app:
        employee = t.person(app, "employee")

        assert [employee.create().status_code for _ in range(3)] == [201, 201, 429]


# Nobody works on the ticket they requested.


def requester_as(team, role):
    """The requester after an administrator changed their role, signed in again."""
    changed = team.admin.http.patch(f"/api/v1/users/{team.employee.id}", json={"role": role},
                                    headers=team.admin.headers())
    assert changed.status_code == 200, changed.text
    return t.Person(team.employee.id, team.employee.email, a.SignedIn(team.app, team.employee.email))


@pytest.mark.parametrize("start", ["open", "in_progress", "resolved"])
def test_the_requester_cannot_be_assigned(team, start):
    ticket = team.ticket(start, assigned=start != "open")
    requester = requester_as(team, "it_support")
    before, counts = t.row(team.app, ticket["id"]), t.counts(team.app)

    response = team.admin.assign(ticket["id"], requester.id, ticket["version"])

    assert response.status_code == 409, response.text
    assert t.code(response) == "ASSIGNEE_IS_REQUESTER"
    assert t.row(team.app, ticket["id"]) == before
    assert t.counts(team.app) == counts
    assert requester.get(ticket["id"]).status_code == 404


@pytest.mark.parametrize("role", ["employee", "admin"])
def test_the_requester_is_refused_whatever_their_role_now_is(team, role):
    ticket = team.ticket("open")
    if role != "employee":
        requester_as(team, role)

    response = team.admin.assign(ticket["id"], team.employee.id, 1)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "ASSIGNEE_IS_REQUESTER")


def test_earlier_checks_still_come_first_for_the_requester(team):
    ticket = team.ticket("closed")
    requester_as(team, "it_support")

    stale = team.admin.assign(ticket["id"], team.employee.id, 1)
    closed = team.admin.assign(ticket["id"], team.employee.id, ticket["version"])

    assert t.code(stale) == "VERSION_CONFLICT"
    assert t.code(closed) == "TICKET_CLOSED"


def test_someone_else_can_still_be_assigned(team):
    ticket = team.ticket("open")
    requester_as(team, "it_support")

    assert team.admin.assign(ticket["id"], team.support.id, 1).status_code == 200


def test_a_requester_who_became_admin_keeps_the_admin_status_rules(team):
    """Accepted residual risk: administrator status rules do not look at who requested."""
    ticket = team.ticket("in_progress")
    requester = requester_as(team, "admin")

    resolved = t.ok(requester.status(ticket["id"], "resolved", ticket["version"], "My own ticket"))
    closed = t.ok(requester.status(ticket["id"], "closed", resolved["version"]))

    assert closed["status"] == "closed" and closed["requester"]["id"] == requester.id
    assert closed["assignee"]["id"] == team.support.id


# Text must show something, and a title may not reorder itself.

ZERO_WIDTH = chr(0x200B) * 20


@pytest.mark.parametrize("change", [
    {"title": ZERO_WIDTH}, {"description": ZERO_WIDTH}, {"title": chr(0x0301) * 10},
    {"title": "Invoice " + chr(0x202E) + "gpj.exe"}, {"title": "Wrapped " + chr(0x2067) + "text" + chr(0x2069)},
], ids=["invisible-title", "invisible-description", "marks-only", "override", "isolate"])
def test_unreadable_text_creates_nothing(team, change):
    response = team.employee.create(**change)

    assert response.status_code == 422, response.text
    assert t.code(response) == "VALIDATION_ERROR"
    assert response.json()["error"]["details"][0]["field"] == next(iter(change))
    assert t.counts(team.app) == (0, 0)


def test_an_invisible_note_changes_nothing(team):
    ticket = team.ticket("in_progress")

    response = team.support.status(ticket["id"], "resolved", ticket["version"], ZERO_WIDTH)

    assert response.status_code == 422, response.text
    assert t.row(team.app, ticket["id"]).version == ticket["version"]


def test_multilingual_and_emoji_text_is_stored_unchanged(team):
    title = "Komputer 电脑 الحاسوب " + "👩" + chr(0x200D) + "💻"
    description = "💻🔥📶 first line\nโน้ตบุ๊ก மடிக்கணினி"

    created = t.ok(team.employee.create(title=title, description=description))

    seen = team.admin.get(created["id"]).json()
    assert (seen["title"], seen["description"]) == (title, description)
