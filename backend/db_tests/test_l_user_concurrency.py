"""Races around user management, on separate real connections.

Ticket endpoints do not exist yet. `ticket_change` stands in for them and follows their rules:
lock users in ascending id (assignee FOR SHARE), revalidate, then lock the ticket FOR UPDATE.
"""

import threading

import pytest
from sqlalchemy import func, select

from app.auth import sessions
from app.auth.service import ADMIN_GUARD_KEY
from app.db.models import Session as UserSession
from app.db.models import Ticket, TicketEvent, User
from db_tests import auth_support as a
from db_tests import user_support as u


class Refused(Exception):
    pass


def ticket_change(app, who, ticket_id, assignee_id, kind, locked=None, go=None):
    """kind: assign (open, unassigned), reopen (resolved to in_progress) or bump (a new version)."""
    with app.state.db() as db, db.begin():
        modes = {who.user_id, assignee_id}
        rows = {i: sessions.lock_user(db, i, modify=False) for i in sorted(modes)}
        if db.execute(select(UserSession.id).where(UserSession.id == who.session_id)).first() is None:
            raise Refused("signed out")
        assignee = rows[assignee_id]
        if not assignee.is_active or assignee.role != "it_support":
            raise Refused("assignee is not active IT support")
        if locked:
            locked.set()
            assert go.wait(10)
        ticket = db.execute(
            select(Ticket).where(Ticket.id == ticket_id).with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        old_status, old_assignee = ticket.status, ticket.assignee_id
        if kind == "bump" and old_assignee != assignee_id:
            raise Refused("version conflict")
        now = sessions.db_now(db)
        ticket.version += 1
        ticket.updated_at = now
        if kind == "assign":
            ticket.assignee_id = assignee_id
            event = dict(event_type="assigned", to_status=old_status)
        elif kind == "reopen":
            ticket.status, ticket.resolved_at = "in_progress", None
            event = dict(event_type="status_changed", to_status="in_progress", note="Synthetic reason")
        else:
            ticket.status = "in_progress" if old_status == "open" else "resolved"
            ticket.resolved_at = now if ticket.status == "resolved" else None
            event = dict(event_type="status_changed", to_status=ticket.status,
                         note="Synthetic note" if ticket.status == "resolved" else None)
        db.add(TicketEvent(ticket_id=ticket_id, actor_id=who.user_id, from_status=old_status,
                           from_assignee_id=old_assignee, to_assignee_id=ticket.assignee_id,
                           ticket_version=ticket.version, created_at=now, **event))


def assert_history_is_consistent(app):
    with app.state.db() as db, db.begin():
        tickets = db.execute(select(Ticket.id, Ticket.version, Ticket.status, Ticket.assignee_id,
                                    Ticket.updated_at)).all()
        bad = db.execute(
            select(func.count()).select_from(Ticket).join(User, User.id == Ticket.assignee_id)
            .where(Ticket.status.in_(["open", "in_progress"]),
                   ~(User.is_active & (User.role == "it_support")))
        ).scalar_one()
    assert bad == 0, "active work assigned to someone who is not active IT support"
    for row in tickets:
        history = u.events(app, row.id)
        assert [e.ticket_version for e in history] == list(range(2, row.version + 1))
        times = [e.created_at for e in history]
        assert times == sorted(times)
        if history:
            assert (history[-1].to_status, history[-1].to_assignee_id) == (row.status, row.assignee_id)
            assert history[-1].created_at == row.updated_at


@pytest.fixture
def team(app_under_test):
    app = app_under_test
    admin_id, admin = u.admin(app)
    requester, _ = a.make_user(app)
    support, email = a.make_user(app, role="it_support")
    return app, admin, admin_id, requester, support, email


CASES = [("assign", "open", False), ("reopen", "resolved", True)]
LOSSES = [{"is_active": False}, {"role": "employee"}]


@pytest.mark.parametrize("kind,status,assigned", CASES, ids=["assignment", "reopen"])
@pytest.mark.parametrize("loss", LOSSES, ids=["deactivation", "role-change"])
def test_02_to_04_a_ticket_change_in_flight_is_undone_by_the_later_removal(team, kind, status, assigned, loss):
    app, admin, _, requester, support, _ = team
    ticket_id = u.make_ticket(app, requester, status, support if assigned else None)
    who = a.identity(app, admin)
    locked, go = threading.Event(), threading.Event()
    with a.threads() as pool:
        change = pool.submit(ticket_change, app, who, ticket_id, support, kind, locked, go)
        try:
            assert locked.wait(5)
            removal = pool.submit(u.patch, admin, support, **loss)
            a.wait_until_blocked(app)
            assert not removal.done()
        finally:
            go.set()
        change.result(timeout=15)
        assert removal.result(timeout=15).status_code == 200

    row = u.ticket(app, ticket_id)
    assert (row.status, row.assignee_id, row.version) == ("open", None, 3)
    assert_history_is_consistent(app)


@pytest.mark.parametrize("kind,status,assigned", CASES, ids=["assignment", "reopen"])
@pytest.mark.parametrize("loss", LOSSES, ids=["deactivation", "role-change"])
def test_02_to_04_a_ticket_change_after_a_removal_in_flight_is_refused(team, kind, status, assigned, loss):
    app, admin, _, requester, support, _ = team
    ticket_id = u.make_ticket(app, requester, status, support if assigned else None)
    before = u.ticket(app, ticket_id)
    who = a.identity(app, admin)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            user = sessions.lock_user(db, support, modify=True)  # the removal's lock
            change = pool.submit(ticket_change, app, who, ticket_id, support, kind)
            a.wait_until_blocked(app)
            if "role" in loss:
                user.role = loss["role"]
            else:
                a.revoke_account(db, support)
        with pytest.raises(Refused, match="not active IT support"):
            change.result(timeout=15)

    assert u.ticket(app, ticket_id) == before


@pytest.mark.parametrize("first,second", [
    ({"is_active": False}, {"is_active": False}),
    ({"is_active": False}, {"role": "employee"}),
    ({"role": "employee"}, {"is_active": False}),
    ({"role": "employee"}, {"role": "it_support"}),
], ids=["deactivate-deactivate", "deactivate-demote", "demote-deactivate", "demote-demote"])
def test_09_two_administrators_removing_each_other_leave_one(app_under_test, first, second):
    app = app_under_test
    one_id, one = u.admin(app)
    two_id, two = u.admin(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            db.execute(select(func.pg_advisory_xact_lock(ADMIN_GUARD_KEY)))
            requests = [pool.submit(u.patch, one, two_id, **first),
                        pool.submit(u.patch, two, one_id, **second)]
            a.wait_until_blocked(app, 2)
        statuses = sorted(f.result(timeout=20).status_code for f in requests)

    assert statuses == [200, 401]
    assert len(u.active_admins(app)) == 1


def test_10_role_change_against_deactivation_of_one_support_user(team):
    app, admin, _, requester, support, _ = team
    _, second_admin = u.admin(app)
    tickets = [u.make_ticket(app, requester, "in_progress", support) for _ in range(5)]
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            db.execute(select(func.pg_advisory_xact_lock(ADMIN_GUARD_KEY)))
            requests = [pool.submit(u.patch, admin, support, role="employee"),
                        pool.submit(u.patch, second_admin, support, is_active=False)]
            a.wait_until_blocked(app, 2)
        assert [f.result(timeout=20).status_code for f in requests] == [200, 200]

    row = a.user_row(app, support)
    assert (row.role, row.is_active) == ("employee", False)
    assert len(u.events(app)) == len(tickets)  # one event per ticket, not two
    assert_history_is_consistent(app)


def test_14_deactivation_against_changes_to_the_same_tickets_does_not_deadlock(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    _, worker = u.admin(app)
    requester, _ = a.make_user(app)
    who = a.identity(app, worker)
    for _ in range(8):
        support, email = a.make_user(app, role="it_support")
        own = a.identity(app, a.SignedIn(app, email))
        tickets = [u.make_ticket(app, requester, "open", support) for _ in range(6)]

        def change(actor, ticket_id):
            try:
                ticket_change(app, actor, ticket_id, support, "bump")
            except Refused:
                return "refused"
            return "changed"

        with a.threads(8) as pool:
            work = [pool.submit(change, own if n % 2 else who, t) for n, t in enumerate(reversed(tickets))]
            removal = pool.submit(u.patch, admin, support, is_active=False)
            for future in work:
                assert future.result(timeout=20) in ("changed", "refused")  # no deadlock error
            assert removal.result(timeout=20).status_code == 200
    assert_history_is_consistent(app)


@pytest.mark.parametrize("action", ["create", "update", "reset"])
def test_05_an_administrator_revoked_while_waiting_changes_nothing(app_under_test, action):
    app = app_under_test
    admin_id, admin = u.admin(app)
    target_id, _ = a.make_user(app)
    before, count = a.user_row(app, target_id), u.count_users(app)
    request = {
        "create": lambda: u.create(admin),
        "update": lambda: u.patch(admin, target_id, is_active=False),
        "reset": lambda: u.reset(admin, target_id),
    }[action]
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            a.revoke_account(db, admin_id)
            pending = pool.submit(request)
            a.wait_until_blocked(app)
        response = pending.result(timeout=20)

    assert response.status_code == 401
    assert a.user_row(app, target_id) == before and u.count_users(app) == count


@pytest.mark.parametrize("action", ["rename", "deactivate", "reset"])
def test_a_change_to_a_user_waits_for_that_users_change_in_flight(app_under_test, action):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    who = a.identity(app, a.SignedIn(app, email))
    request = {
        "rename": lambda: u.patch(admin, target_id, full_name="Later Name"),
        "deactivate": lambda: u.patch(admin, target_id, is_active=False),
        "reset": lambda: u.reset(admin, target_id),
    }[action]
    change = a.HeldChange(app, who, f"Change before {action}")
    with a.threads() as pool:
        running = pool.submit(change.run)
        try:
            assert change.locked.wait(5)
            pending = pool.submit(request)
            a.wait_until_blocked(app)
            assert not pending.done()
        finally:
            change.go.set()
        assert running.result(timeout=15) == "committed"
        assert pending.result(timeout=15).status_code in (200, 204)

    assert a.ticket_count(app, f"Change before {action}") == 1


def test_06_login_waiting_on_a_reset_gets_no_session(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, target_id, modify=False)  # holds both requests back
            resetting = pool.submit(u.reset, admin, target_id)
            a.wait_until_blocked(app)
            signing_in = pool.submit(a.post_login, a.client(app), email)
        assert resetting.result(timeout=20).status_code == 204
        response = signing_in.result(timeout=20)

    # Whichever ran first, the old password leaves no session behind after the reset.
    assert response.status_code in (200, 401)
    assert a.session_rows(app, target_id) == []


def test_reset_does_not_overwrite_a_password_changed_meanwhile(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, _ = a.make_user(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            user = sessions.lock_user(db, target_id, modify=True)
            pending = pool.submit(u.reset, admin, target_id)
            a.wait_until_blocked(app)
            user.password_hash = app.state.passwords.hash(a.OTHER_PASSWORD)
        response = pending.result(timeout=20)

    assert (response.status_code, u.code(response)) == (409, "CONCURRENT_UPDATE")
    assert a.user_row(app, target_id).must_change_password is False


def test_two_creations_of_one_email_give_one_account(app_under_test):
    app = app_under_test
    _, one = u.admin(app)
    _, two = u.admin(app)
    for n in range(6):
        email = f"race{n}@example.com"
        with a.threads() as pool:
            requests = [pool.submit(u.create, one, email=email), pool.submit(u.create, two, email=email)]
            statuses = sorted(f.result(timeout=20).status_code for f in requests)
        assert statuses == [201, 409]
    assert u.count_users(app) == 8
