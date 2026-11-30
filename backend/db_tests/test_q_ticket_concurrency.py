"""Ticket races with the real endpoints, on separate connections.

A request is held back by locking a row it needs, and the next step waits until PostgreSQL
reports it blocked.
"""

import random
from contextlib import contextmanager

import pytest
from sqlalchemy import select

from app.auth import sessions
from app.db.models import Ticket
from db_tests import auth_support as a
from db_tests import ticket_support as t


@pytest.fixture
def team(app_under_test):
    return t.team(app_under_test)


@contextmanager
def ticket_held(app, ticket_id):
    """Hold a ticket row, so that a request stops after locking its users."""
    with app.state.db() as db, db.begin():
        db.execute(select(Ticket.id).where(Ticket.id == ticket_id).with_for_update())
        yield


def patch_user(team, user_id, **body):
    return team.admin.http.patch(f"/api/v1/users/{user_id}", json=body, headers=team.admin.headers())


LOSSES = {"deactivation": {"is_active": False}, "role-change": {"role": "employee"}}


@pytest.mark.parametrize("kinds", [("assign", "assign"), ("status", "status"), ("assign", "status")],
                         ids="-".join)
def test_01_two_changes_to_one_version_give_one_success(team, kinds):
    app = team.app
    others = [t.person(app, "it_support") for _ in range(2)]
    second_admin = t.person(app, "admin")
    ticket = team.ticket("open", assigned=True)

    def change(kind, who, assignee):
        if kind == "assign":
            return who.assign(ticket["id"], assignee.id, ticket["version"])
        return who.status(ticket["id"], "in_progress", ticket["version"])

    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            first = pool.submit(change, kinds[0], team.admin, others[0])
            second = pool.submit(change, kinds[1], second_admin, others[1])
            a.wait_until_blocked(app, 2)
        responses = [first.result(timeout=15), second.result(timeout=15)]

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 409], [r.text for r in responses]
    assert [t.code(r) for r in responses if r.status_code == 409] == ["VERSION_CONFLICT"]
    assert t.row(app, ticket["id"]).version == ticket["version"] + 1
    t.assert_history_is_consistent(app)


@pytest.mark.parametrize("loss", LOSSES)
def test_02_03_an_assignment_in_flight_is_undone_by_the_later_removal(team, loss):
    app = team.app
    ticket = team.ticket("open")
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            assigning = pool.submit(team.admin.assign, ticket["id"], team.support.id, 1)
            a.wait_until_blocked(app)  # holds the assignee FOR SHARE
            removing = pool.submit(patch_user, team, team.support.id, **LOSSES[loss])
            a.wait_until_blocked(app, 2)
            assert not removing.done()
        assert assigning.result(timeout=15).status_code == 200
        assert removing.result(timeout=15).status_code == 200

    row = t.row(app, ticket["id"])
    assert (row.status, row.assignee_id, row.version) == ("open", None, 3)
    t.assert_history_is_consistent(app)


@pytest.mark.parametrize("loss,status,code", [("deactivation", 409, "ASSIGNEE_INACTIVE"),
                                              ("role-change", 422, "VALIDATION_ERROR")])
def test_02_03_an_assignment_behind_a_removal_is_refused(team, loss, status, code):
    app = team.app
    busy = team.ticket("in_progress")  # the removal has to lock this one, and waits
    ticket = team.ticket("open")
    second_admin = t.person(app, "admin")
    with a.threads() as pool:
        with ticket_held(app, busy["id"]):
            removing = pool.submit(patch_user, team, team.support.id, **LOSSES[loss])
            a.wait_until_blocked(app)  # holds the support user FOR NO KEY UPDATE
            assigning = pool.submit(second_admin.assign, ticket["id"], team.support.id, 1)
            a.wait_until_blocked(app, 2)
        assert removing.result(timeout=15).status_code == 200
        response = assigning.result(timeout=15)

    assert (response.status_code, t.code(response)) == (status, code)
    assert t.row(app, ticket["id"]).version == 1
    t.assert_history_is_consistent(app)


def test_04_a_reopen_in_flight_is_undone_by_a_later_deactivation(team):
    app = team.app
    ticket = team.ticket("resolved")
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            reopening = pool.submit(team.admin.status, ticket["id"], "in_progress", ticket["version"], "Again")
            a.wait_until_blocked(app)
            removing = pool.submit(patch_user, team, team.support.id, is_active=False)
            a.wait_until_blocked(app, 2)
        assert reopening.result(timeout=15).status_code == 200
        assert removing.result(timeout=15).status_code == 200

    row = t.row(app, ticket["id"])
    assert (row.status, row.assignee_id) == ("open", None)
    t.assert_history_is_consistent(app)


def test_04_a_reopen_behind_a_deactivation_is_refused(team):
    app = team.app
    busy = team.ticket("in_progress")
    ticket = team.ticket("resolved")
    second_admin = t.person(app, "admin")
    with a.threads() as pool:
        with ticket_held(app, busy["id"]):
            removing = pool.submit(patch_user, team, team.support.id, is_active=False)
            a.wait_until_blocked(app)
            reopening = pool.submit(second_admin.status, ticket["id"], "in_progress", ticket["version"], "Again")
            a.wait_until_blocked(app, 2)
        assert removing.result(timeout=15).status_code == 200
        response = reopening.result(timeout=15)

    assert (response.status_code, t.code(response)) == (409, "ASSIGNEE_INACTIVE")
    assert t.row(app, ticket["id"]).status == "resolved"
    t.assert_history_is_consistent(app)


REVOCATIONS = {
    "deactivation": lambda team, who: patch_user(team, who.id, is_active=False),
    "role-change": lambda team, who: patch_user(team, who.id, role="employee"),
    "password-reset": lambda team, who: team.admin.http.post(
        f"/api/v1/users/{who.id}/reset-password", json={"temporary_password": "synthetic-temporary-9"},
        headers=team.admin.headers()),
}


@pytest.mark.parametrize("revocation", REVOCATIONS)
def test_05_a_status_change_behind_a_revocation_is_401(team, revocation):
    app = team.app
    ticket = team.ticket("in_progress")
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            # Stand in for the revocation's lock, so that the request is certainly behind it.
            user = sessions.lock_user(db, team.support.id, modify=True)
            changing = pool.submit(team.support.status, ticket["id"], "resolved", ticket["version"], "Done")
            a.wait_until_blocked(app)
            if revocation == "deactivation":
                a.revoke_account(db, user.id)
            else:
                sessions.delete_all(db, user.id)
        response = changing.result(timeout=15)

    assert response.status_code == 401
    assert t.row(app, ticket["id"]).status == "in_progress"


@pytest.mark.parametrize("revocation", REVOCATIONS)
def test_05_a_revocation_behind_a_status_change_waits_for_it(team, revocation):
    app = team.app
    ticket = team.ticket("in_progress")
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            changing = pool.submit(team.support.status, ticket["id"], "resolved", ticket["version"], "Done")
            a.wait_until_blocked(app)
            revoking = pool.submit(REVOCATIONS[revocation], team, team.support)
            a.wait_until_blocked(app, 2)
            assert not revoking.done()
        assert changing.result(timeout=15).status_code == 200
        assert revoking.result(timeout=15).status_code in (200, 204)

    assert t.row(app, ticket["id"]).status == "resolved"
    assert team.support.get(ticket["id"]).status_code == 401
    t.assert_history_is_consistent(app)


@pytest.mark.parametrize("action", ["create", "assign"])
def test_05_an_actor_revoked_while_waiting_changes_nothing(team, action):
    app = team.app
    ticket = team.ticket("open")
    actor = team.employee if action == "create" else team.admin
    counts = t.counts(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            a.revoke_account(db, actor.id)
            pending = pool.submit(actor.create) if action == "create" else pool.submit(
                actor.assign, ticket["id"], team.support.id, 1)
            a.wait_until_blocked(app)
        response = pending.result(timeout=15)

    assert response.status_code == 401
    assert t.counts(app) == counts


def test_a_ticket_that_moved_between_reading_and_locking_is_a_conflict(team):
    app = team.app
    second = t.person(app, "it_support")
    ticket = team.ticket("open", assigned=True)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, team.admin.id, modify=True)  # stops it before the ticket lock
            pending = pool.submit(team.admin.assign, ticket["id"], second.id, ticket["version"])
            a.wait_until_blocked(app)
            db.execute(Ticket.__table__.update().where(Ticket.id == ticket["id"]).values(assignee_id=None))
        response = pending.result(timeout=15)

    assert (response.status_code, t.code(response)) == (409, "VERSION_CONFLICT")


def test_14_mixed_changes_and_deactivations_never_deadlock(app_under_test):
    app = app_under_test
    team = t.team(app)
    admins = [team.admin, t.person(app, "admin")]
    chooser = random.Random(20261127)  # the same requests on every run

    for _ in range(4):
        supports = [t.person(app, "it_support") for _ in range(2)]
        team.support = supports[0]
        tickets = [team.ticket("open", assigned=True) for _ in range(4)]

        def act(seed):
            local = random.Random(seed)
            ticket = local.choice(tickets)
            current = admins[0].get(ticket["id"]).json()
            who = local.choice([*admins, *supports])
            kind = local.choice(["assign", "status", "status"])
            if kind == "assign":
                return local.choice(admins).assign(
                    current["id"], local.choice([None, supports[0].id, supports[1].id]), current["version"])
            target = {"open": "in_progress", "in_progress": "resolved", "resolved": "in_progress",
                      "closed": "open"}[current["status"]]
            return who.status(current["id"], target, current["version"], "Synthetic race note")

        with a.threads(8) as pool:
            work = [pool.submit(act, chooser.randrange(10**9)) for _ in range(24)]
            removal = pool.submit(patch_user, team, supports[0].id, is_active=False)
            responses = [f.result(timeout=30) for f in work]
            assert removal.result(timeout=30).status_code == 200

        for response in responses:
            # No deadlock or lock timeout, and no server error.
            assert response.status_code in (200, 401, 403, 404, 409, 422, 429), response.text
            if response.status_code == 409:
                assert t.code(response) != "CONCURRENT_UPDATE", response.text
        t.assert_history_is_consistent(app)
