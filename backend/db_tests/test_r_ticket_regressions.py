"""Regressions for: expiry during lock waits, input bounds, paging and races."""

import json
import time
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.auth import sessions
from app.db.models import Session as UserSession
from app.tickets.router import CREATE_MAX_BYTES
from db_tests import auth_support as a
from db_tests import ticket_support as t


@pytest.fixture
def team(app_under_test):
    return t.team(app_under_test)


def ticket_held(app, ticket_id):
    from db_tests.test_q_ticket_concurrency import ticket_held as held

    return held(app, ticket_id)


def patch_user(team, user_id, **body):
    return team.admin.http.patch(f"/api/v1/users/{user_id}", json=body, headers=team.admin.headers())


# Session expiry while waiting for a ticket lock.


def expire_soon(app, person, seconds=2):
    a.age_session(app, person.browser.token_hash, created=60, seen=0, expires_in=seconds)


def wait_until_expired(app, person):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        with app.state.db() as db, db.begin():
            expires = db.execute(select(UserSession.expires_at).where(
                UserSession.token_hash == person.browser.token_hash)).scalar_one()
            if sessions.db_now(db) > expires + timedelta(milliseconds=100):
                return
        time.sleep(0.05)
    raise AssertionError("the session did not expire")


@pytest.mark.parametrize("action", ["assign", "status-support", "status-admin", "deactivate-support"])
def test_a_session_that_expires_during_a_ticket_lock_wait_changes_nothing(team, action):
    app = team.app
    ticket = team.ticket("open" if action == "assign" else "in_progress")
    actor = team.support if action == "status-support" else team.admin
    before, counts = t.row(app, ticket["id"]), t.counts(app)
    expire_soon(app, actor)

    def change():
        if action == "assign":
            return team.admin.assign(ticket["id"], team.support.id, ticket["version"])
        if action == "deactivate-support":
            return patch_user(team, team.support.id, is_active=False)
        return actor.status(ticket["id"], "resolved", ticket["version"], "Synthetic note")

    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            pending = pool.submit(change)
            a.wait_until_blocked(app)  # past authentication and the user locks
            wait_until_expired(app, actor)
        response = pending.result(timeout=15)

    assert response.status_code == 401, f"{response.status_code} {response.text[:200]}"
    assert t.code(response) == "UNAUTHENTICATED"
    assert t.row(app, ticket["id"]) == before
    assert t.counts(app) == counts
    assert a.user_row(app, team.support.id).is_active


def test_a_session_still_valid_after_a_ticket_lock_wait_commits(team):
    app = team.app
    ticket = team.ticket("in_progress")
    expire_soon(app, team.support, seconds=30)
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            pending = pool.submit(team.support.status, ticket["id"], "resolved", ticket["version"], "Done")
            a.wait_until_blocked(app)
        assert pending.result(timeout=15).status_code == 200


def test_a_lock_timeout_on_a_ticket_is_409_and_a_retry_succeeds(team):
    app = team.app
    ticket = team.ticket("in_progress")
    counts = t.counts(app)
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            pending = pool.submit(team.support.status, ticket["id"], "resolved", ticket["version"], "Done")
            response = pending.result(timeout=15)  # the 5 second lock timeout

    assert (response.status_code, t.code(response)) == (409, "CONCURRENT_UPDATE")
    assert t.counts(app) == counts
    assert team.support.status(ticket["id"], "resolved", ticket["version"], "Done").status_code == 200


# Logout and login against a real ticket change from the same session.


def end_session(app, team, kind):
    """Return a call that ends the admin's session through the real endpoints."""
    if kind == "logout":
        return lambda: team.admin.browser.logout()
    other = a.client(app)
    other.cookies.set(a.COOKIE, team.admin.browser.cookie)
    _, email = a.make_user(app)
    return lambda: a.post_login(other, email)  # login replaces the presented session


@pytest.mark.parametrize("kind", ["logout", "login-presenting-the-session"])
def test_15_16_a_session_ending_waits_for_a_ticket_change_in_flight(team, kind):
    app = team.app
    ticket = team.ticket("open")
    ending = end_session(app, team, kind)
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            changing = pool.submit(team.admin.assign, ticket["id"], team.support.id, 1)
            a.wait_until_blocked(app)
            ended = pool.submit(ending)
            a.wait_until_blocked(app, 2)
            assert not ended.done()
        assert changing.result(timeout=15).status_code == 200
        assert ended.result(timeout=15).status_code in (200, 204)

    assert t.row(app, ticket["id"]).assignee_id == team.support.id
    assert not a.session_rows(app, team.admin.id)
    t.assert_history_is_consistent(app)


@pytest.mark.parametrize("kind", ["logout", "login-presenting-the-session"])
def test_15_16_a_ticket_change_after_its_session_ended_is_401(team, kind):
    app = team.app
    ticket = team.ticket("open")
    ending = end_session(app, team, kind)
    assert team.support.id < team.admin.id  # so the change waits before locking its actor
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, team.support.id, modify=True)
            changing = pool.submit(team.admin.assign, ticket["id"], team.support.id, 1)
            a.wait_until_blocked(app)
            assert pool.submit(ending).result(timeout=15).status_code in (200, 204)
        response = changing.result(timeout=15)

    assert response.status_code == 401
    assert t.row(app, ticket["id"]).version == 1


# Races with the assignee that the other tests do not reach.


def test_reassignment_in_flight_survives_deactivation_of_the_old_assignee(team):
    app = team.app
    second = t.person(app, "it_support")
    ticket = team.ticket("in_progress")
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            moving = pool.submit(team.admin.assign, ticket["id"], second.id, ticket["version"])
            a.wait_until_blocked(app)  # holds the old and new assignee FOR SHARE
            removing = pool.submit(patch_user, team, team.support.id, is_active=False)
            a.wait_until_blocked(app, 2)
        assert moving.result(timeout=15).status_code == 200
        assert removing.result(timeout=15).status_code == 200

    row = t.row(app, ticket["id"])
    assert (row.status, row.assignee_id) == ("in_progress", second.id)
    t.assert_history_is_consistent(app)


@pytest.mark.parametrize("change", ["reassign", "resolve"])
def test_a_change_behind_deactivation_of_the_current_assignee_is_a_conflict(team, change):
    app = team.app
    second = t.person(app, "it_support")
    second_admin = t.person(app, "admin")
    busy = team.ticket("in_progress")  # lower id: the deactivation stops here
    ticket = team.ticket("in_progress")
    with a.threads() as pool:
        with ticket_held(app, busy["id"]):
            removing = pool.submit(patch_user, team, team.support.id, is_active=False)
            a.wait_until_blocked(app)
            pending = pool.submit(second_admin.assign, ticket["id"], second.id, ticket["version"]) \
                if change == "reassign" else pool.submit(
                    second_admin.status, ticket["id"], "resolved", ticket["version"], "Done")
            a.wait_until_blocked(app, 2)
        assert removing.result(timeout=15).status_code == 200
        response = pending.result(timeout=15)

    assert (response.status_code, t.code(response)) == (409, "VERSION_CONFLICT")
    row = t.row(app, ticket["id"])
    assert (row.status, row.assignee_id) == ("open", None)
    t.assert_history_is_consistent(app)


def test_a_resolve_in_flight_keeps_the_assignee_who_is_then_deactivated(team):
    app = team.app
    ticket = team.ticket("in_progress")
    with a.threads() as pool:
        with ticket_held(app, ticket["id"]):
            resolving = pool.submit(team.admin.status, ticket["id"], "resolved", ticket["version"], "Done")
            a.wait_until_blocked(app)
            removing = pool.submit(patch_user, team, team.support.id, is_active=False)
            a.wait_until_blocked(app, 2)
        assert resolving.result(timeout=15).status_code == 200
        assert removing.result(timeout=15).status_code == 200

    row = t.row(app, ticket["id"])
    assert (row.status, row.assignee_id) == ("resolved", team.support.id)
    t.assert_history_is_consistent(app)


# Request size and Unicode.


def post_raw(team, body: bytes, chunked=False):
    content = iter([body[i:i + 8192] for i in range(0, len(body), 8192)]) if chunked else body
    return team.employee.http.post(
        t.TICKETS, content=content,
        headers=team.employee.headers() | {"content-type": "application/json"})


@pytest.mark.parametrize("chunked", [False, True], ids=["sized", "chunked"])
@pytest.mark.parametrize("extra,status", [(0, 201), (1, 422)], ids=["at-limit", "over-limit"])
def test_the_create_body_limit_is_exact(team, chunked, extra, status):
    body = json.dumps(t.GOOD).encode()
    body += b" " * (CREATE_MAX_BYTES + extra - len(body))  # JSON allows trailing white space

    response = post_raw(team, body, chunked)

    assert response.status_code == status, response.text
    assert t.counts(team.app) == ((1, 1) if status == 201 else (0, 0))


def test_other_ticket_requests_keep_the_16_kib_limit(team):
    ticket = team.ticket("open")
    body = json.dumps({"assignee_id": team.support.id, "version": 1}).encode()
    body += b" " * (16 * 1024 + 1 - len(body))

    response = team.admin.http.put(
        f"{t.TICKETS}/{ticket['id']}/assignee", content=body,
        headers=team.admin.headers() | {"content-type": "application/json"})

    assert response.status_code == 422
    assert t.row(team.app, ticket["id"]).version == 1


def raw_ticket(title: bytes, extra: bytes = b"") -> bytes:
    return (b'{' + extra + b'"title":"' + title + b'",'
            b'"description":"Demo: fails after restart.","priority":"medium"}')


@pytest.mark.parametrize("body", [
    raw_ticket(rb"abcde\ud800"), raw_ticket(rb"abcde\udc00"), raw_ticket(b"abcde\xff\xfe"),
    raw_ticket(b"abcde\xed\xa0\x80"), raw_ticket(rb"abcde\u0000"), raw_ticket(rb"abc\u0085def"),
    raw_ticket(b"abcdef", rb'"\ud800":1,'), raw_ticket(b"abcdef", b'"x":' + b"[" * 5000 + b"]" * 5000 + b","),
], ids=["high-surrogate", "low-surrogate", "bad-utf8", "surrogate-bytes", "nul", "next-line",
        "surrogate-key", "deep-nesting"])
def test_malformed_text_is_422_and_never_a_server_error(team, body):
    response = post_raw(team, body)

    assert (response.status_code, t.code(response)) == (422, "VALIDATION_ERROR"), response.text
    assert t.counts(team.app) == (0, 0)


@pytest.mark.parametrize("separator", ["\u2028", "\u2029"], ids=["line", "paragraph"])
def test_a_title_is_a_single_line(team, separator):
    response = team.employee.create(title=f"first{separator}second")

    assert response.status_code == 422, f"{response.status_code} {response.text[:60]!a}"
    kept = team.employee.create(description=f"first line{separator}second line")
    assert kept.status_code == 201 and kept.json()["description"] == f"first line{separator}second line"


# Paging bounds.


@pytest.mark.parametrize("role", ["employee", "support", "admin"])
def test_the_largest_page_is_empty_and_still_reports_the_total(team, role):
    team.ticket("open", assigned=True)

    response = getattr(team, role).listing("?page=1000000&page_size=100")

    assert response.status_code == 200
    assert response.json() == {"items": [], "page": 1_000_000, "page_size": 100, "total": 1}


@pytest.mark.parametrize("query", ["?page=1000001", "?page=" + "9" * 40, "?page=-1", "?page=1.5",
                                   "?page_size=0", "?page_size=1000000"])
def test_pages_outside_the_bounds_are_422(team, query):
    assert team.admin.listing(query).status_code == 422
