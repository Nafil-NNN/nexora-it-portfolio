"""The session reference against real sessions in a real database.

Cookies and references are always given explicitly, on a client that has never signed in, so a
stale value is never replaced by a newer one without the test saying so. What the database holds
is read separately, as the owner role. Where order matters it is forced: by a row lock, confirmed
by the database reporting the request as waiting, or by holding a function until released.
"""

import base64
import hashlib
import threading
from dataclasses import dataclass

import pytest
from sqlalchemy import text

from app.auth import sessions
from app.dashboard import service as dashboard_service
from app.tickets import service as ticket_service
from app.users import service as user_service
from db_tests import auth_support as a
from db_tests import integration_support as i
from db_tests import ticket_support as t

API = "/api/v1"
REF = "x-session-ref"
TABLES = ("users", "sessions", "tickets", "ticket_events")
UNKNOWN_REF = "u" * 43


def reference_of(token_hash: bytes) -> str:
    """The documented derivation, written out again so that the application is not its own witness."""
    digest = hashlib.sha256(b"nexora/session-ref/v1\x00" + token_hash).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def hash_of(cookie: str) -> bytes:
    return hashlib.sha256(base64.urlsafe_b64decode(cookie + "=")).digest()


@dataclass(frozen=True)
class Pair:
    """What one sign-in was given. Nothing here changes afterwards."""

    cookie: str
    ref: str
    csrf: str
    user_id: int


def from_answer(response) -> Pair:
    assert response.status_code == 200, response.text
    body = response.json()
    return Pair(response.cookies[a.COOKIE], body["session_ref"], body["csrf_token"], body["user"]["id"])


def sign_in(app, email: str, password: str = a.PASSWORD, presenting: str | None = None) -> Pair:
    http = a.client(app)
    if presenting:
        http.cookies.set(a.COOKIE, presenting)
    return from_answer(a.post_login(http, email, password))


def send(app, method: str, path: str, *, cookie: str, ref: str | None, csrf: str | None = None,
         body: dict | None = None):
    """One request carrying exactly these values."""
    headers = {"origin": a.ORIGIN, "cookie": f"{a.COOKIE}={cookie}"}
    if ref is not None:
        headers[REF] = ref
    if csrf is not None:
        headers["x-csrf-token"] = csrf
    return a.client(app).request(method, API + path, json=body, headers=headers)


def get(app, path: str, pair: Pair, *, ref: str | None = None):
    return send(app, "GET", path, cookie=pair.cookie, ref=pair.ref if ref is None else ref)


def me(app, cookie: str):
    return send(app, "GET", "/auth/me", cookie=cookie, ref=None)


def state(owner) -> dict:
    with owner.connect() as connection:
        return {
            table: connection.execute(text(f"SELECT * FROM public.{table} ORDER BY id")).all()
            for table in TABLES
        }


def session_row(owner, cookie: str):
    with owner.connect() as connection:
        return connection.execute(
            text("SELECT * FROM public.sessions WHERE token_hash = :h"), {"h": hash_of(cookie)}
        ).one_or_none()


def make_touch_due(app, *pairs: Pair) -> None:
    for pair in pairs:
        a.age_session(app, hash_of(pair.cookie), created=600, seen=120, expires_in=3600)


def assert_mismatch(response) -> None:
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "SESSION_MISMATCH"
    assert set(response.json()) == {"error"}
    assert "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"


def assert_signed_out(response) -> None:
    assert (response.status_code, t.code(response)) == (401, "UNAUTHENTICATED"), response.text


# The thirteen bound operations.


@dataclass(frozen=True)
class Operation:
    method: str
    template: str  # as the application declares it, below /api/v1
    status: int
    roles: tuple[str, ...]

    def path(self, world) -> str:
        return self.template.replace("{ticket_id}", str(world.ticket["id"])).replace(
            "{user_id}", str(world.target.id))

    def body(self, world) -> dict | None:
        return {
            "change-password": {"current_password": a.PASSWORD, "new_password": a.OTHER_PASSWORD},
            "create-ticket": t.GOOD,
            "assign": {"assignee_id": world.other_support.id, "version": world.ticket["version"]},
            "status": {"status": "resolved", "version": world.ticket["version"], "note": "Synthetic"},
            "create-user": {"email": "bound@example.com", "full_name": "Bound Person",
                            "role": "employee", "temporary_password": "synthetic-temporary-1"},
            "update-user": {"full_name": "Renamed Person"},
            "reset-password": {"temporary_password": "synthetic-temporary-1"},
        }.get(NAMES[self])


EVERY_ROLE = ("employee", "it_support", "admin")
OPERATIONS = {
    "dashboard": Operation("GET", "/dashboard", 200, EVERY_ROLE),
    "tickets": Operation("GET", "/tickets", 200, EVERY_ROLE),
    "ticket": Operation("GET", "/tickets/{ticket_id}", 200, EVERY_ROLE),
    "users": Operation("GET", "/users", 200, ("admin",)),
    "user": Operation("GET", "/users/{user_id}", 200, ("admin",)),
    "logout": Operation("POST", "/auth/logout", 204, EVERY_ROLE),
    "change-password": Operation("POST", "/auth/change-password", 200, EVERY_ROLE),
    "create-ticket": Operation("POST", "/tickets", 201, ("employee",)),
    "assign": Operation("PUT", "/tickets/{ticket_id}/assignee", 200, ("admin",)),
    "status": Operation("POST", "/tickets/{ticket_id}/status", 200, ("it_support", "admin")),
    "create-user": Operation("POST", "/users", 201, ("admin",)),
    "update-user": Operation("PATCH", "/users/{user_id}", 200, ("admin",)),
    "reset-password": Operation("POST", "/users/{user_id}/reset-password", 204, ("admin",)),
}
NAMES = {operation: name for name, operation in OPERATIONS.items()}
WRITES = tuple(n for n, o in OPERATIONS.items() if o.method != "GET")
ACCOUNT_CHANGES = {"create-user": "user.create", "update-user": "user.update",
                   "reset-password": "user.password_reset"}


class World:
    def __init__(self, app):
        self.app = app
        self.team = t.team(app)
        self.other_support = t.person(app, "it_support")
        self.target = t.person(app, "employee")
        self.ticket = self.team.ticket("in_progress")  # the employee's, assigned to the support

    def person(self, role: str) -> t.Person:
        return {"employee": self.team.employee, "it_support": self.team.support,
                "admin": self.team.admin}[role]

    def call(self, name: str, pair: Pair, *, cookie=None, ref=None, omit_ref=False):
        operation = OPERATIONS[name]
        return send(
            self.app, operation.method, operation.path(self), cookie=cookie or pair.cookie,
            ref=None if omit_ref else (pair.ref if ref is None else ref),
            csrf=pair.csrf if operation.method != "GET" else None, body=operation.body(self))


def test_the_operations_are_every_bound_route_of_the_application(app_under_test):
    declared = {(method.upper(), path) for path, operations in app_under_test.openapi()["paths"].items()
                for method in operations}
    unbound = {("GET", f"{API}/health"), ("POST", f"{API}/auth/login"), ("GET", f"{API}/auth/me"),
               ("GET", f"{API}/auth/demo-accounts"), ("POST", f"{API}/auth/demo-login")}

    assert declared - unbound == {(o.method, API + o.template) for o in OPERATIONS.values()}
    assert unbound <= declared and len(OPERATIONS) == 13


# Another account's cookie with the first account's reference.


@pytest.mark.parametrize("how", ["both-sessions-live", "signed-in-over-it"])
def test_d1_another_accounts_cookie_is_not_answered_under_the_old_reference(app_under_test, owner, how):
    app = app_under_test
    world = World(app)
    mine = sign_in(app, world.team.employee.email)
    presenting = mine.cookie if how == "signed-in-over-it" else None
    theirs = sign_in(app, world.team.admin.email, presenting=presenting)
    make_touch_due(app, theirs)
    before = state(owner)

    for name in ("dashboard", "tickets", "ticket", "users", "user"):
        response = world.call(name, theirs, ref=mine.ref)
        assert_mismatch(response)
        assert "Synthetic" not in response.text and "@" not in response.text
    for name in WRITES:
        assert_mismatch(world.call(name, theirs, ref=mine.ref))

    assert state(owner) == before
    if how == "signed-in-over-it":
        assert_signed_out(get(app, "/dashboard", mine))
    assert get(app, "/users", theirs).status_code == 200
    assert session_row(owner, theirs.cookie).last_seen_at > before["sessions"][-1].last_seen_at


# The same account signs in again.


@pytest.mark.parametrize("presenting_the_old", [True, False], ids=["same-browser", "elsewhere"])
def test_d2_a_new_sign_in_of_the_same_account_needs_its_own_reference(
    app_under_test, owner, presenting_the_old
):
    app = app_under_test
    world = World(app)
    old = sign_in(app, world.team.employee.email)
    new = sign_in(app, world.team.employee.email,
                  presenting=old.cookie if presenting_the_old else None)
    make_touch_due(app, new)
    before = state(owner)

    assert new.ref != old.ref
    assert_mismatch(get(app, "/tickets", new, ref=old.ref))
    assert_mismatch(world.call("create-ticket", new, ref=old.ref))
    assert state(owner) == before

    if presenting_the_old:  # the old cookie is gone: signed out, not a mismatch
        assert_signed_out(get(app, "/tickets", old))
        assert_signed_out(get(app, "/tickets", old, ref=new.ref))
    else:  # both sessions live, each under its own reference
        assert get(app, "/tickets", old).status_code == 200
        assert_mismatch(get(app, "/tickets", old, ref=new.ref))
    assert get(app, "/tickets", new).status_code == 200
    assert world.call("create-ticket", new).status_code == 201


# A password change replaces the session.


@pytest.mark.parametrize("temporary", [False, True], ids=["own-password", "temporary-password"])
def test_d3_a_password_change_gives_a_new_reference_and_ends_the_old(app_under_test, owner, temporary):
    app = app_under_test
    user_id, email = a.make_user(app, must_change_password=temporary)
    old = sign_in(app, email)
    if temporary:  # the reference is looked at before the password gate
        assert t.code(get(app, "/dashboard", old)) == "PASSWORD_CHANGE_REQUIRED"
        assert_mismatch(get(app, "/dashboard", old, ref=UNKNOWN_REF))

    change = send(app, "POST", "/auth/change-password", cookie=old.cookie, ref=old.ref, csrf=old.csrf,
                  body={"current_password": a.PASSWORD, "new_password": a.OTHER_PASSWORD})
    new = from_answer(change)

    stored = state(owner)["sessions"]
    assert len(stored) == 1 and stored[0].user_id == user_id
    assert new.ref == reference_of(stored[0].token_hash) == reference_of(hash_of(new.cookie))
    assert new.ref != old.ref
    make_touch_due(app, new)
    before = state(owner)
    assert_mismatch(get(app, "/dashboard", new, ref=old.ref))
    assert_mismatch(send(app, "POST", "/auth/logout", cookie=new.cookie, ref=old.ref, csrf=new.csrf))
    assert state(owner) == before
    assert_signed_out(get(app, "/dashboard", old))
    assert get(app, "/dashboard", new).status_code == 200


# Whatever ends a session answers 401, whatever reference is sent.

ENDINGS = ["logout", "password-reset", "deactivation", "role-change", "idle-expiry", "absolute-expiry"]


@pytest.mark.parametrize("ending", ENDINGS)
def test_d4_an_ended_session_is_signed_out_before_the_reference_is_looked_at(
    app_under_test, owner, ending
):
    app = app_under_test
    world = World(app)
    manager = t.person(app, "admin")
    caller = world.team.admin
    pair = sign_in(app, caller.email)
    path = f"{API}/users/{caller.id}"
    if ending == "logout":
        assert world.call("logout", pair).status_code == 204
    elif ending == "password-reset":
        assert manager.http.post(f"{path}/reset-password", headers=manager.headers(),
                                 json={"temporary_password": "synthetic-temporary-9"}).status_code == 204
    elif ending in ("deactivation", "role-change"):
        change = {"is_active": False} if ending == "deactivation" else {"role": "employee"}
        assert manager.http.patch(path, json=change, headers=manager.headers()).status_code == 200
    elif ending == "idle-expiry":
        a.age_session(app, hash_of(pair.cookie), created=7200, seen=1900, expires_in=3600)
    else:
        a.age_session(app, hash_of(pair.cookie), created=30_000, seen=100, expires_in=-1)
    before = state(owner)

    for name in OPERATIONS:
        for choice in ({}, {"ref": UNKNOWN_REF}, {"omit_ref": True}):
            response = world.call(name, pair, **choice)
            assert_signed_out(response)
            # Only sign-out clears the cookie of a session that is gone, as before.
            assert ("set-cookie" in response.headers) == (name == "logout"), (name, choice)
    assert_signed_out(me(app, pair.cookie))
    assert state(owner) == before


# A change of name does not change the session.


def test_d5_a_name_change_keeps_the_reference(app_under_test, owner):
    app = app_under_test
    world = World(app)
    pair = sign_in(app, world.team.employee.email)
    token_hash = session_row(owner, pair.cookie).token_hash
    manager = world.team.admin
    assert manager.http.patch(f"{API}/users/{pair.user_id}", headers=manager.headers(),
                              json={"full_name": "New Name"}).status_code == 200

    seen = me(app, pair.cookie).json()

    assert (seen["session_ref"], seen["user"]["full_name"]) == (pair.ref, "New Name")
    assert session_row(owner, pair.cookie).token_hash == token_hash
    assert get(app, "/dashboard", pair).status_code == 200


# The session ends after the checks and before the read's query.

HELD_READS = {
    "dashboard": (dashboard_service, "ticket_counts"),
    "tickets": (ticket_service, "list_tickets"),
    "ticket": (ticket_service, "get_ticket"),
    "users": (user_service, "list_users"),
    "user": (user_service, "get_user"),
}
READS_BY_ROLE = [(name, role) for name in HELD_READS for role in OPERATIONS[name].roles]


def hold_first_call(monkeypatch, module, name):
    """The first call waits until released; later calls, made by other requests, pass."""
    entered, release = threading.Event(), threading.Event()
    real = getattr(module, name)

    def waiting(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, waiting)
    return entered, release


@pytest.mark.parametrize("ending", ["deactivated", "signed-in-again", "another-account"])
@pytest.mark.parametrize("name, role", READS_BY_ROLE)
def test_d6_a_read_overtaken_by_the_end_of_its_session_shows_only_that_accounts_data(
    app_under_test, owner, monkeypatch, name, role, ending
):
    app = app_under_test
    module, function = HELD_READS[name]
    world = World(app)
    stranger = t.person(app, "employee")
    assert stranger.create().status_code == 201  # another account's ticket, never to be shown
    person = world.person(role)
    pair = sign_in(app, person.email)
    expected = world.call(name, pair)
    assert expected.status_code == 200
    # What this role may see, worked out from the raw rows.
    scope = {"employee": "requester", "it_support": "assignee"}.get(role)
    if name == "dashboard":
        assert expected.json() == i.stored_counts(app, **({scope: pair.user_id} if scope else {}))
    if name == "tickets":
        listed = expected.json()["items"]
        if scope:
            assert listed and {item[scope]["id"] for item in listed} == {pair.user_id}
        else:
            assert len(listed) == len(state(owner)["tickets"]) == 2
    entered, release = hold_first_call(monkeypatch, module, function)

    with a.threads() as pool:
        pending = pool.submit(world.call, name, pair)
        try:
            assert entered.wait(10)  # past the session and reference checks, not yet read
            if ending == "deactivated":
                with app.state.db() as db, db.begin():
                    a.revoke_account(db, pair.user_id)
            else:
                email = person.email if ending == "signed-in-again" else stranger.email
                later = sign_in(app, email, presenting=pair.cookie)
            assert session_row(owner, pair.cookie) is None  # committed before the read goes on
        finally:
            release.set()
        response = pending.result(timeout=15)

    assert response.status_code == 200, response.text
    # The accepted limit: it completes, for the verified account and with that account's scope.
    seen = expected.json()
    if (name, ending) == ("users", "deactivated"):  # the list itself shows the caller as it now is
        next(item for item in seen["items"] if item["id"] == pair.user_id)["is_active"] = False
    assert response.json() == seen
    assert_signed_out(world.call(name, pair))
    if ending != "deactivated":
        assert_mismatch(world.call(name, later, ref=pair.ref))


# The session ends after the checks and before the change locks its actor.


@pytest.fixture
def limited(db, clean_rows):
    """One ticket and one password attempt are allowed, so a consumed one shows."""
    with a.application(db, rate_limit_tickets_short=1, rate_limit_password_change=1) as application:
        yield application


def writer_for(app, world: World, name: str, role: str) -> t.Person:
    if name == "create-ticket":
        return t.person(app, role)  # has created nothing yet
    return world.person(role)


WRITES_BY_ROLE = [(name, role) for name in WRITES for role in OPERATIONS[name].roles]


@pytest.mark.parametrize("ending", ["session-deleted", "deactivated"])
@pytest.mark.parametrize("name, role", WRITES_BY_ROLE)
def test_d7_a_change_overtaken_by_the_end_of_its_session_does_nothing(
    limited, owner, name, role, ending
):
    app = limited
    world = World(app)
    person = writer_for(app, world, name, role)
    pair = sign_in(app, person.email)
    records = len(i.audit_records(app))

    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, person.id, modify=True)
            pending = pool.submit(world.call, name, pair)
            a.wait_until_blocked(app)  # every dependency has passed; revalidation is waiting
            assert not pending.done()
            before = state(owner)
            if ending == "session-deleted":
                sessions.delete_one(db, hash_of(pair.cookie))
            else:
                a.revoke_account(db, person.id)
        response = pending.result(timeout=15)

    assert_signed_out(response)
    after = state(owner)
    assert (after["tickets"], after["ticket_events"]) == (before["tickets"], before["ticket_events"])
    if ending == "session-deleted":
        assert after["users"] == before["users"]
        assert after["sessions"] == [s for s in before["sessions"] if s.token_hash != hash_of(pair.cookie)]
    else:
        assert [u for u in after["users"] if u.id != person.id] == [
            u for u in before["users"] if u.id != person.id]
        changed = next(u for u in after["users"] if u.id == person.id)
        original = next(u for u in before["users"] if u.id == person.id)
        assert (changed.password_hash, changed.is_active) == (original.password_hash, False)
        assert after["sessions"] == [s for s in before["sessions"] if s.user_id != person.id]

    written = i.audit_records(app)[records:]
    if name in ACCOUNT_CHANGES:
        assert [(r["action"], r["outcome"], r["actor_id"], r["reason"]) for r in written] == [
            (ACCOUNT_CHANGES[name], "refused", person.id, "UNAUTHENTICATED")]
    else:
        assert written == []

    # Nothing stayed counted: the single allowed attempt is still there.
    if ending == "session-deleted" and name in ("create-ticket", "change-password"):
        again = sign_in(app, person.email)
        assert world.call(name, again).status_code == OPERATIONS[name].status


@pytest.mark.parametrize("name", WRITES)
def test_d7_a_change_that_cannot_get_its_lock_does_nothing_and_counts_nothing(limited, owner, name):
    app = limited
    world = World(app)
    role = OPERATIONS[name].roles[-1] if name != "logout" else "employee"
    person = writer_for(app, world, name, role)
    pair = sign_in(app, person.email)
    records = len(i.audit_records(app))
    before = state(owner)

    with app.state.db() as db, db.begin():
        sessions.lock_user(db, person.id, modify=True)  # held for longer than the lock timeout
        response = world.call(name, pair)

    assert (response.status_code, t.code(response)) == (409, "CONCURRENT_UPDATE"), response.text
    assert "set-cookie" not in response.headers
    assert state(owner) == before
    assert [(r["action"], r["outcome"], r["actor_id"], r["reason"])
            for r in i.audit_records(app)[records:]] == (
        [(ACCOUNT_CHANGES[name], "refused", person.id, "CONCURRENT_UPDATE")]
        if name in ACCOUNT_CHANGES else [])
    # The same session and the single allowed attempt are both still there.
    assert world.call(name, pair).status_code == OPERATIONS[name].status


# Two sign-ins at once.


@pytest.mark.parametrize("case", ["no-cookie", "one-cookie", "two-accounts-one-cookie"])
def test_d8_sign_ins_at_once_each_get_the_reference_of_their_own_session(app_under_test, owner, case):
    app = app_under_test
    first_id, first = a.make_user(app)
    second_id, second = a.make_user(app) if case == "two-accounts-one-cookie" else (first_id, first)
    old = None if case == "no-cookie" else sign_in(app, first)

    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            for user_id in sorted({first_id, second_id}):
                sessions.lock_user(db, user_id, modify=True)
            running = [pool.submit(sign_in, app, email, a.PASSWORD, old.cookie if old else None)
                       for email in (first, second)]
            a.wait_until_blocked(app, 2)  # both have verified the password and are waiting
        one, two = [job.result(timeout=15) for job in running]

    assert one.cookie != two.cookie and one.ref != two.ref
    assert (one.user_id, two.user_id) == (first_id, second_id)
    # Several sessions may be live afterwards: that is not what this contract prevents.
    assert sorted(s.token_hash for s in state(owner)["sessions"]) == sorted(
        [hash_of(one.cookie), hash_of(two.cookie)])
    for mine, other in ((one, two), (two, one)):
        assert mine.ref == reference_of(hash_of(mine.cookie))
        assert me(app, mine.cookie).json()["session_ref"] == mine.ref
        assert get(app, "/dashboard", mine).status_code == 200
        assert_mismatch(get(app, "/dashboard", mine, ref=other.ref))
    if old:
        assert_signed_out(get(app, "/dashboard", old))


# A refusal costs the session and the account nothing.


def test_d9_a_mismatch_does_not_extend_count_clear_or_change_anything(limited, owner):
    app = limited
    world = World(app)
    creator = t.person(app, "employee")
    admin = sign_in(app, world.team.admin.email)
    employee = sign_in(app, creator.email)
    other = sign_in(app, creator.email)
    make_touch_due(app, admin, employee)
    records = len(i.audit_records(app))
    before = state(owner)

    for name in OPERATIONS:
        pair = admin if OPERATIONS[name].roles == ("admin",) or name == "status" else employee
        for choice in ({"omit_ref": True}, {"ref": other.ref}, {"ref": UNKNOWN_REF}):
            assert_mismatch(world.call(name, pair, **choice))
    wrong_password = {"current_password": "not-the-password-1", "new_password": a.OTHER_PASSWORD}

    def change(ref):
        return send(app, "POST", "/auth/change-password", cookie=employee.cookie, ref=ref,
                    csrf=employee.csrf, body=wrong_password)

    for _ in range(3):
        assert_mismatch(change(UNKNOWN_REF))

    assert state(owner) == before  # last_seen_at, failed attempts, tickets, events and all

    written = i.audit_records(app)[records:]
    assert [(r["action"], r["outcome"], r["actor_id"], r["target_id"], r["reason"]) for r in written] == [
        (action, "refused", None, None if name == "create-user" else world.target.id, "SESSION_MISMATCH")
        for name, action in ACCOUNT_CHANGES.items() for _ in range(3)]
    logged = "".join(p.read_text() for p in app.state.settings.audit_log_dir.glob("audit-*.jsonl"))
    for value in (admin.ref, admin.csrf, admin.cookie, other.ref, UNKNOWN_REF):
        assert value not in logged

    # The limits are real, and none of the refused requests used them.
    assert world.call("create-ticket", employee).status_code == 201
    assert world.call("create-ticket", employee).status_code == 429
    assert t.code(change(employee.ref)) == "INVALID_CREDENTIALS"
    assert change(employee.ref).status_code == 429
    assert session_row(owner, employee.cookie).last_seen_at > next(
        s.last_seen_at for s in before["sessions"] if s.token_hash == hash_of(employee.cookie))


def test_d9_a_csrf_refusal_still_names_the_account(app_under_test):
    app = app_under_test
    world = World(app)
    admin = sign_in(app, world.team.admin.email)
    records = len(i.audit_records(app))

    response = send(app, "POST", "/users", cookie=admin.cookie, ref=admin.ref, csrf="c" * 43, body={})

    assert t.code(response) == "CSRF_FAILED"
    assert [(r["actor_id"], r["reason"]) for r in i.audit_records(app)[records:]] == [
        (admin.user_id, "CSRF_FAILED")]


# Every bound operation, for every role allowed to use it.


@pytest.mark.parametrize("name, role", [(n, r) for n, o in OPERATIONS.items() for r in o.roles])
def test_d10_each_operation_refuses_a_wrong_reference_and_accepts_its_own(
    app_under_test, owner, name, role
):
    app = app_under_test
    world = World(app)
    person = world.person(role)
    pair = sign_in(app, person.email)
    make_touch_due(app, pair)
    records = len(i.audit_records(app))
    before = state(owner)

    # person.browser is another live session of the same account.
    assert_mismatch(world.call(name, pair, ref=person.browser.body["session_ref"]))
    assert_mismatch(world.call(name, pair, omit_ref=True))
    assert state(owner) == before

    response = world.call(name, pair)

    assert response.status_code == OPERATIONS[name].status, response.text
    after = state(owner)
    users = {u.id: u for u in after["users"]}
    tickets = {row.id: row for row in after["tickets"]}
    if OPERATIONS[name].method == "GET":
        assert (after["users"], after["tickets"], after["ticket_events"]) == (
            before["users"], before["tickets"], before["ticket_events"])
        assert session_row(owner, pair.cookie).last_seen_at > next(
            s.last_seen_at for s in before["sessions"] if s.token_hash == hash_of(pair.cookie))
    elif name == "logout":
        assert session_row(owner, pair.cookie) is None
    elif name == "change-password":
        assert users[pair.user_id].password_hash != next(
            u.password_hash for u in before["users"] if u.id == pair.user_id)
        assert session_row(owner, pair.cookie) is None
    elif name == "create-ticket":
        assert (len(after["tickets"]), len(after["ticket_events"])) == (
            len(before["tickets"]) + 1, len(before["ticket_events"]) + 1)
    elif name in ("assign", "status"):
        changed = tickets[world.ticket["id"]]
        assert changed.version == world.ticket["version"] + 1
        assert len(after["ticket_events"]) == len(before["ticket_events"]) + 1
        if name == "assign":
            assert changed.assignee_id == world.other_support.id
        else:
            assert changed.status == "resolved"
    elif name == "create-user":
        assert len(after["users"]) == len(before["users"]) + 1
    elif name == "update-user":
        assert users[world.target.id].full_name == "Renamed Person"
    else:
        assert users[world.target.id].must_change_password is True
    successes = [r for r in i.audit_records(app)[records:] if r["outcome"] == "success"]
    assert [(r["action"], r["actor_id"]) for r in successes] == (
        [(ACCOUNT_CHANGES[name], pair.user_id)] if name in ACCOUNT_CHANGES else [])
