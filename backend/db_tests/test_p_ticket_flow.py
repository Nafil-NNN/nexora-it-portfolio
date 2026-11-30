"""Transitions, assignment, versions, lifecycle, visibility, time and atomicity."""

from itertools import product

import pytest

from app.db.models import TicketEvent
from db_tests import auth_support as a
from db_tests import ticket_support as t

STATES = ["open", "in_progress", "resolved", "closed"]
# Written from the workflow rules, independently of the code: who may, and is a note required.
ALLOWED = {
    ("open", "in_progress"): ({"support", "admin"}, False),
    ("in_progress", "resolved"): ({"support", "admin"}, True),
    ("resolved", "closed"): ({"admin"}, False),
    ("resolved", "in_progress"): ({"support", "admin"}, True),
    ("closed", "open"): ({"admin"}, True),
    ("open", "closed"): ({"admin"}, True),
}


@pytest.fixture
def team(app_under_test):
    return t.team(app_under_test)


@pytest.mark.parametrize("start,end,actor", list(product(STATES, STATES, ["support", "admin"])))
def test_every_status_pair_for_support_and_admin(team, start, end, actor):
    ticket = team.ticket(start, assigned=True)
    who = team.support if actor == "support" else team.admin
    before = t.row(team.app, ticket["id"])

    response = who.status(ticket["id"], end, ticket["version"], "Synthetic reason")

    rule = ALLOWED.get((start, end))
    if rule is None:
        assert (response.status_code, t.code(response)) == (409, "INVALID_TRANSITION")
    elif actor not in rule[0]:
        assert (response.status_code, t.code(response)) == (403, "FORBIDDEN")
    else:
        body = t.ok(response)
        assert (body["status"], body["version"]) == (end, ticket["version"] + 1)
        t.assert_history_is_consistent(team.app)
        return
    assert t.row(team.app, ticket["id"]) == before


@pytest.mark.parametrize("pair", [p for p, (_, needed) in ALLOWED.items() if needed])
def test_notes_are_required_where_the_table_says(team, pair):
    start, end = pair
    ticket = team.ticket(start, assigned=True)

    missing = team.admin.status(ticket["id"], end, ticket["version"])

    assert (missing.status_code, missing.json()["error"]["details"][0]["field"]) == (422, "note")
    assert t.row(team.app, ticket["id"]).version == ticket["version"]


@pytest.mark.parametrize("start,end", [("open", "in_progress"), ("resolved", "closed")])
def test_optional_notes_are_kept_when_given(team, start, end):
    ticket = team.ticket(start, assigned=True)

    t.ok(team.admin.status(ticket["id"], end, ticket["version"], "  Optional remark  "))

    assert t.events(team.app, ticket["id"])[-1].note == "Optional remark"


def test_work_cannot_start_without_an_assignee(team):
    ticket = team.ticket("open")

    response = team.admin.status(ticket["id"], "in_progress", 1)

    assert (response.status_code, t.code(response)) == (409, "ASSIGNEE_REQUIRED")


def test_cancelling_an_unassigned_ticket(team):
    ticket = team.ticket("open")

    body = t.ok(team.admin.status(ticket["id"], "closed", 1, "Duplicate request"))

    assert (body["status"], body["assignee"], body["resolved_at"]) == ("closed", None, None)
    assert body["closed_at"] == body["updated_at"]


def test_assign_reassign_and_unassign(team):
    app, admin = team.app, team.admin
    second = t.person(app, "it_support")
    ticket = team.ticket("open")["id"]

    assert t.ok(admin.assign(ticket, team.support.id, 1))["assignee"]["id"] == team.support.id
    assert t.ok(admin.assign(ticket, second.id, 2))["status"] == "open"
    assert t.ok(admin.assign(ticket, None, 3))["assignee"] is None
    t.ok(admin.assign(ticket, team.support.id, 4))
    t.ok(admin.status(ticket, "in_progress", 5))
    assert t.ok(admin.assign(ticket, second.id, 6))["status"] == "in_progress"
    body = t.ok(admin.assign(ticket, None, 7))

    assert (body["status"], body["assignee"], body["version"]) == ("open", None, 8)
    kinds = [(e.event_type, e.from_status, e.to_status) for e in t.events(app, ticket)]
    assert kinds[-3:] == [("status_changed", "open", "in_progress"),
                          ("assigned", "in_progress", "in_progress"), ("unassigned", "in_progress", "open")]
    t.assert_history_is_consistent(app)


def test_a_resolved_ticket_can_be_reassigned_but_not_unassigned(team):
    second = t.person(team.app, "it_support")
    ticket = team.ticket("resolved")

    refused = team.admin.assign(ticket["id"], None, ticket["version"])
    moved = t.ok(team.admin.assign(ticket["id"], second.id, ticket["version"]))

    assert (refused.status_code, t.code(refused)) == (409, "ASSIGNEE_REQUIRED")
    assert (moved["status"], moved["resolved_at"]) == ("resolved", ticket["resolved_at"])


@pytest.mark.parametrize(
    "case,status,code",
    [("closed-ticket", 409, "TICKET_CLOSED"), ("same-assignee", 422, "VALIDATION_ERROR"),
     ("unassign-unassigned", 422, "VALIDATION_ERROR"), ("employee", 422, "VALIDATION_ERROR"),
     ("admin", 422, "VALIDATION_ERROR"), ("missing", 422, "VALIDATION_ERROR"),
     ("inactive-support", 409, "ASSIGNEE_INACTIVE"), ("inactive-employee", 422, "VALIDATION_ERROR")],
)
def test_refused_assignments(team, case, status, code):
    app = team.app
    ticket = team.ticket("closed" if case == "closed-ticket" else "open",
                         assigned=case in ("closed-ticket", "same-assignee"))
    second = t.person(app, "it_support")
    bystander = t.person(app, "employee")  # not the requester, who has a refusal of their own
    target = {"closed-ticket": second.id, "same-assignee": team.support.id, "unassign-unassigned": None,
              "employee": bystander.id, "admin": team.admin.id, "missing": 999999,
              "inactive-support": second.id, "inactive-employee": bystander.id}[case]
    if case.startswith("inactive"):
        a.execute(app, "UPDATE users SET is_active = false, deactivated_at = clock_timestamp() WHERE id = :i", i=target)
    before, counts = t.row(app, ticket["id"]), t.counts(app)

    response = team.admin.assign(ticket["id"], target, ticket["version"])

    assert (response.status_code, t.code(response)) == (status, code), response.text
    assert t.row(app, ticket["id"]) == before and t.counts(app) == counts


@pytest.mark.parametrize("endpoint", ["assign", "status"])
@pytest.mark.parametrize("offset", [-1, 1], ids=["stale", "ahead"])
def test_a_wrong_version_is_a_conflict_before_any_rule(team, endpoint, offset):
    ticket = team.ticket("closed")  # every change to it would also break a rule
    version = ticket["version"] + offset
    before = t.row(team.app, ticket["id"])

    response = (team.admin.assign(ticket["id"], team.support.id, version) if endpoint == "assign"
                else team.admin.status(ticket["id"], "resolved", version, "x"))

    assert (response.status_code, t.code(response)) == (409, "VERSION_CONFLICT")
    assert response.json()["error"]["message"] == "Ticket changed; reload and retry"
    assert t.row(team.app, ticket["id"]) == before


def test_the_whole_lifecycle_persists_with_consistent_times(team):
    app, employee, support, admin = team.app, team.employee, team.support, team.admin
    ticket = t.ok(employee.create())["id"]
    t.ok(admin.assign(ticket, support.id, 1))
    started = t.ok(support.status(ticket, "in_progress", 2))
    resolved = t.ok(support.status(ticket, "resolved", 3, "Replaced the adapter"))
    reopened = t.ok(support.status(ticket, "in_progress", 4, "It failed again"))
    again = t.ok(support.status(ticket, "resolved", 5, "Updated the driver"))
    closed = t.ok(admin.status(ticket, "closed", 6))

    assert resolved["resolved_at"] == resolved["updated_at"] > started["updated_at"]
    assert reopened["resolved_at"] is None
    assert again["resolved_at"] == again["updated_at"]
    assert closed["closed_at"] == closed["updated_at"] and closed["resolved_at"] == again["resolved_at"]
    assert closed["created_at"] <= closed["resolved_at"] <= closed["closed_at"]
    assert t.ok(employee.get(ticket)) == closed

    reborn = t.ok(admin.status(ticket, "open", 7, "Customer reports it again"))

    assert (reborn["status"], reborn["assignee"], reborn["resolved_at"], reborn["closed_at"]) == (
        "open", None, None, None)
    assert [e.note for e in t.events(app, ticket)] == [
        None, None, None, "Replaced the adapter", "It failed again", "Updated the driver", None,
        "Customer reports it again"]
    times = [e.created_at for e in t.events(app, ticket)]
    assert times == sorted(times)
    for field in ["title", "description", "priority", "requester", "created_at"]:
        assert reborn[field] == t.ok(admin.get(ticket))[field]
    t.assert_history_is_consistent(app)


def test_what_everyone_sees_after_support_is_deactivated_or_changes_role(team):
    app, admin, support = team.app, team.admin, team.support
    done = team.ticket("resolved")["id"]
    archived = team.ticket("closed")["id"]
    active = team.ticket("in_progress")["id"]

    def users(**body):
        response = admin.http.patch(f"/api/v1/users/{support.id}", json=body, headers=admin.headers())
        assert response.status_code == 200, response.text

    def seen():
        browser = a.SignedIn(app, support.email, "synthetic-temporary-1" if temporary else a.PASSWORD)
        if temporary:
            changed = browser.change_password("synthetic-temporary-1", a.OTHER_PASSWORD)
            browser.adopt(changed.json())
        return sorted(i["id"] for i in browser.http.get(t.TICKETS).json()["items"])

    users(is_active=False)
    assert support.listing().status_code == 401
    for viewer in [admin, team.employee]:
        assert t.ok(viewer.get(done))["assignee"]["id"] == support.id
        assert t.ok(viewer.get(active))["assignee"] is None

    reopen = admin.status(done, "in_progress", t.ok(admin.get(done))["version"], "Check again")
    assert (reopen.status_code, t.code(reopen)) == (409, "ASSIGNEE_INACTIVE")

    users(is_active=True, temporary_password="synthetic-temporary-1")
    temporary = True
    assert seen() == sorted([done, archived])  # historical work only

    users(role="employee")
    temporary = False
    browser = a.SignedIn(app, support.email, a.OTHER_PASSWORD)
    assert browser.http.get(t.TICKETS).json()["total"] == 0
    assert browser.http.get(f"{t.TICKETS}/{done}").status_code == 404
    reopen = admin.status(done, "in_progress", t.ok(admin.get(done))["version"], "Check again")
    assert (reopen.status_code, t.code(reopen)) == (409, "ASSIGNEE_INACTIVE")

    second = t.person(app, "it_support")  # reassign first, then reopen
    moved = t.ok(admin.assign(done, second.id, t.ok(admin.get(done))["version"]))
    assert t.ok(admin.status(done, "in_progress", moved["version"], "Check again"))["status"] == "in_progress"


@pytest.mark.parametrize("action", ["assign", "status"])
def test_a_failed_event_write_changes_nothing(team, action):
    app = team.app
    ticket = team.ticket("open", assigned=True)
    second = t.person(app, "it_support")
    with app.state.db() as db, db.begin():  # the version the next change would write
        db.add(TicketEvent(ticket_id=ticket["id"], actor_id=team.admin.id, event_type="assigned",
                           from_status="open", to_status="open", to_assignee_id=second.id,
                           ticket_version=ticket["version"] + 1))
    before, history = t.row(app, ticket["id"]), t.events(app, ticket["id"])

    response = (team.admin.assign(ticket["id"], second.id, ticket["version"]) if action == "assign"
                else team.admin.status(ticket["id"], "in_progress", ticket["version"]))

    assert (response.status_code, t.code(response)) == (500, "INTERNAL_ERROR")
    assert t.row(app, ticket["id"]) == before and t.events(app, ticket["id"]) == history


def test_refused_changes_write_no_event(team):
    ticket = team.ticket("open")
    counts = t.counts(team.app)

    team.admin.status(ticket["id"], "resolved", 1, "x")
    team.admin.assign(ticket["id"], None, 1)
    team.admin.assign(ticket["id"], team.support.id, 9)

    assert t.counts(team.app) == counts and t.row(team.app, ticket["id"]).version == 1
