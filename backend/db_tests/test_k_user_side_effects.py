"""What deactivating or re-roling IT support does to tickets, and that it is all or nothing."""

import pytest

from app.db.models import TicketEvent
from db_tests import auth_support as a
from db_tests import user_support as u


@pytest.fixture
def scene(app_under_test):
    app = app_under_test
    admin_id, admin = u.admin(app)
    requester, _ = a.make_user(app)
    support, _ = a.make_user(app, role="it_support")
    other, _ = a.make_user(app, role="it_support")
    tickets = {
        "open": u.make_ticket(app, requester, "open", support),
        "in_progress": u.make_ticket(app, requester, "in_progress", support),
        "resolved": u.make_ticket(app, requester, "resolved", support),
        "closed": u.make_ticket(app, requester, "closed", support),
        "others": u.make_ticket(app, requester, "in_progress", other),
        "unassigned": u.make_ticket(app, requester, "open", None),
    }
    before = {name: u.ticket(app, i) for name, i in tickets.items()}
    return app, admin, admin_id, requester, support, tickets, before


@pytest.mark.parametrize(
    "change",
    [{"is_active": False}, {"role": "employee"}, {"role": "admin"}, {"role": "employee", "is_active": False}],
    ids=["deactivate", "to-employee", "to-admin", "both-at-once"],
)
def test_active_work_returns_to_the_queue_with_one_event_each(scene, change):
    app, admin, admin_id, _, support, tickets, before = scene

    assert u.patch(admin, support, **change).status_code == 200

    now = a.user_row(app, support).updated_at
    for name, from_status in [("open", "open"), ("in_progress", "in_progress")]:
        row = u.ticket(app, tickets[name])
        assert (row.status, row.assignee_id, row.version, row.updated_at) == ("open", None, 2, now)
        assert row.resolved_at is None and row.closed_at is None
        assert row.created_at == before[name].created_at
        (event,) = u.events(app, tickets[name])
        assert (event.event_type, event.from_status, event.to_status) == ("unassigned", from_status, "open")
        assert (event.from_assignee_id, event.to_assignee_id) == (support, None)
        assert (event.actor_id, event.ticket_version, event.note, event.created_at) == (admin_id, 2, None, now)
    for name in ["resolved", "closed", "others", "unassigned"]:
        assert u.ticket(app, tickets[name]) == before[name], name
    assert len(u.events(app)) == 2
    if change.get("is_active") is False:
        assert a.user_row(app, support).deactivated_at == now


def test_changes_that_keep_the_support_role_touch_no_ticket(scene):
    app, admin, _, requester, support, tickets, before = scene

    assert u.patch(admin, support, full_name="Renamed Support").status_code == 200
    assert u.patch(admin, support, role="it_support", is_active=True).status_code == 200
    assert u.reset(admin, support).status_code == 204
    assert u.patch(admin, requester, is_active=False).status_code == 200  # a requester, not support

    assert {name: u.ticket(app, i) for name, i in tickets.items()} == before
    assert u.events(app) == []


def test_reactivation_does_not_give_the_work_back(scene):
    app, admin, _, _, support, tickets, before = scene
    u.patch(admin, support, is_active=False)

    assert u.patch(admin, support, is_active=True, temporary_password=u.TEMPORARY).status_code == 200

    assert u.ticket(app, tickets["open"]).assignee_id is None
    assert u.ticket(app, tickets["resolved"]).assignee_id == support  # historical, still theirs
    assert len(u.events(app)) == 2


def test_a_failure_part_way_leaves_everything_as_it_was(scene):
    app, admin, admin_id, _, support, tickets, before = scene
    email = a.user_row(app, support).email
    signed_in = a.SignedIn(app, email)
    # History already holds the version the second unassignment would write, so that insert fails.
    with app.state.db() as db, db.begin():
        db.add(TicketEvent(ticket_id=tickets["in_progress"], actor_id=admin_id, event_type="assigned",
                           from_status="open", to_status="open", to_assignee_id=support, ticket_version=2))
    user_before, events_before = a.user_row(app, support), u.events(app)

    response = u.patch(admin, support, is_active=False)

    assert (response.status_code, u.code(response)) == (500, "INTERNAL_ERROR")
    assert a.user_row(app, support) == user_before
    assert {name: u.ticket(app, i) for name, i in tickets.items()} == before
    assert u.events(app) == events_before
    assert signed_in.me().status_code == 200


def test_many_tickets_are_all_returned(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    requester, _ = a.make_user(app)
    support, _ = a.make_user(app, role="it_support")
    tickets = [u.make_ticket(app, requester, "in_progress", support) for _ in range(60)]

    assert u.patch(admin, support, is_active=False).status_code == 200

    assert [e.ticket_id for e in u.events(app)] == tickets
    assert all(u.ticket(app, i).assignee_id is None for i in tickets)
