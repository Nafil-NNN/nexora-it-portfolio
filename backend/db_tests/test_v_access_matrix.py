"""Every route against every kind of caller, and every state change against bad credentials.

The route list is checked against the application, so a new route cannot be left out.
"""

import pytest
from sqlalchemy import select

from app.db.models import Session as UserSession
from app.db.models import Ticket, TicketEvent, User
from db_tests import auth_support as a
from db_tests import ticket_support as t

ACTORS = ("anonymous", "temporary-password", "owner", "other-employee", "assigned-support",
          "other-support", "admin")
ROLE_OF = {"owner": "employee", "other-employee": "employee", "assigned-support": "it_support",
           "other-support": "it_support", "admin": "admin", "temporary-password": "admin"}


def row(anonymous=401, temporary=403, owner=403, other_employee=403, assigned=403, other_support=403,
        admin=200):
    return (anonymous, temporary, owner, other_employee, assigned, other_support, admin)


def everyone(status, anonymous=401, temporary=None):
    return (anonymous, status if temporary is None else temporary) + (status,) * 5


# (method, path as the application declares it) -> expected status for each actor in ACTORS.
MATRIX = {
    ("get", "/api/v1/health"): everyone(200, anonymous=200),
    ("get", "/api/v1/auth/me"): everyone(200),
    ("post", "/api/v1/auth/logout"): everyone(204),
    ("post", "/api/v1/auth/change-password"): everyone(200),
    ("get", "/api/v1/dashboard"): everyone(200, temporary=403),
    ("get", "/api/v1/tickets"): everyone(200, temporary=403),
    ("post", "/api/v1/tickets"): row(owner=201, other_employee=201, admin=403),
    ("get", "/api/v1/tickets/{ticket_id}"): row(owner=200, other_employee=404, assigned=200, other_support=404),
    ("put", "/api/v1/tickets/{ticket_id}/assignee"): row(),
    ("post", "/api/v1/tickets/{ticket_id}/status"): row(assigned=200, other_support=404),
    ("get", "/api/v1/users"): row(),
    ("post", "/api/v1/users"): row(admin=201),
    ("get", "/api/v1/users/{user_id}"): row(),
    ("patch", "/api/v1/users/{user_id}"): row(),
    ("post", "/api/v1/users/{user_id}/reset-password"): row(admin=204),
}
LOGIN = ("post", "/api/v1/auth/login")  # needs no session: covered by its own tests below
# Quick sign-in needs no session either. Off here; on, it is covered by the demonstration tests.
QUICK = {("get", "/api/v1/auth/demo-accounts"), ("post", "/api/v1/auth/demo-login")}


class World:
    def __init__(self, app):
        self.app = app
        self.team = t.team(app)
        self.other_employee = t.person(app, "employee")
        self.other_support = t.person(app, "it_support")
        self.temporary = t.person(app, "admin", must_change_password=True)
        self.target = t.person(app, "employee")
        self.ticket = self.team.ticket("in_progress")

    def actor(self, name):
        return {"anonymous": None, "temporary-password": self.temporary, "owner": self.team.employee,
                "other-employee": self.other_employee, "assigned-support": self.team.support,
                "other-support": self.other_support, "admin": self.team.admin}[name]

    def body(self, route):
        return {
            ("post", "/api/v1/auth/change-password"):
                {"current_password": a.PASSWORD, "new_password": a.OTHER_PASSWORD},
            ("post", "/api/v1/tickets"): t.GOOD,
            ("put", "/api/v1/tickets/{ticket_id}/assignee"):
                {"assignee_id": self.other_support.id, "version": self.ticket["version"]},
            ("post", "/api/v1/tickets/{ticket_id}/status"):
                {"status": "resolved", "version": self.ticket["version"], "note": "Synthetic"},
            ("post", "/api/v1/users"):
                {"email": "matrix@example.com", "full_name": "Matrix", "role": "employee",
                 "temporary_password": "synthetic-temporary-1"},
            ("patch", "/api/v1/users/{user_id}"): {"full_name": "Renamed Person"},
            ("post", "/api/v1/users/{user_id}/reset-password"):
                {"temporary_password": "synthetic-temporary-1"},
        }.get(route)

    def url(self, path):
        return path.replace("{ticket_id}", str(self.ticket["id"])).replace("{user_id}", str(self.target.id))

    def snapshot(self):
        """Everything a request could change."""
        with self.app.state.db() as db, db.begin():
            return (
                db.execute(select(User.__table__).order_by(User.id)).all(),
                db.execute(select(Ticket.__table__).order_by(Ticket.id)).all(),
                db.execute(select(TicketEvent.__table__).order_by(TicketEvent.id)).all(),
                db.execute(select(UserSession.__table__).order_by(UserSession.id)).all(),
            )


@pytest.fixture
def world(app_under_test):
    return World(app_under_test)


def test_the_matrix_lists_every_route_of_the_application(app_under_test):
    declared = {(method, path) for path, operations in app_under_test.openapi()["paths"].items()
                for method in operations}

    assert declared == set(MATRIX) | {LOGIN} | QUICK


@pytest.mark.parametrize("actor", ACTORS)
def test_quick_sign_in_does_nothing_where_it_is_off(world, actor):
    caller = world.actor(actor)
    http = a.client(world.app) if caller is None else caller.http
    headers = {"origin": a.ORIGIN} if caller is None else caller.headers()
    before = world.snapshot()

    listed = http.get("/api/v1/auth/demo-accounts", headers=headers)
    response = http.post("/api/v1/auth/demo-login", json={"role": "admin"}, headers=headers)

    assert listed.json() == {"accounts": []}
    assert response.status_code == 404 and "set-cookie" not in response.headers
    assert world.snapshot() == before


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("route", MATRIX, ids=lambda r: f"{r[0]} {r[1][7:]}")
def test_access(world, route, actor):
    method, path = route
    caller = world.actor(actor)
    http = a.client(world.app) if caller is None else caller.http
    headers = {"origin": a.ORIGIN} if caller is None else caller.headers()
    expected = MATRIX[route][ACTORS.index(actor)]
    before = world.snapshot()

    response = http.request(method, world.url(path), json=world.body(route), headers=headers)

    assert response.status_code == expected, response.text
    if expected >= 400:
        body = response.json()
        assert set(body) == {"error"} and set(body["error"]) == {"code", "message", "details"}
        # The reason matters too: a refusal for the wrong reason would hide a missing check.
        reason = {401: "UNAUTHENTICATED", 403: "FORBIDDEN", 404: "NOT_FOUND"}[expected]
        if actor == "temporary-password" and expected == 403:
            reason = "PASSWORD_CHANGE_REQUIRED"
        assert body["error"]["code"] == reason
        assert world.snapshot() == before, "a refused request changed something"
    assert response.headers["cache-control"] == "no-store"


# State changes with bad credentials. Each is tried as the caller who would otherwise succeed.

WRITERS = {
    ("post", "/api/v1/auth/logout"): "owner",
    ("post", "/api/v1/auth/change-password"): "owner",
    ("post", "/api/v1/tickets"): "owner",
    ("put", "/api/v1/tickets/{ticket_id}/assignee"): "admin",
    ("post", "/api/v1/tickets/{ticket_id}/status"): "assigned-support",
    ("post", "/api/v1/users"): "admin",
    ("patch", "/api/v1/users/{user_id}"): "admin",
    ("post", "/api/v1/users/{user_id}/reset-password"): "admin",
}


def test_every_state_changing_route_is_covered_below():
    assert set(WRITERS) == {route for route in MATRIX if route[0] != "get"}


FORGERIES = ["no-origin", "foreign-origin", "no-token", "another-session-token", "another-user-token"]


def forged(world, caller, kind) -> dict:
    headers = caller.headers()
    if kind == "no-origin":
        del headers["origin"]
    elif kind == "foreign-origin":
        headers["origin"] = "http://evil.example"
    elif kind == "no-token":
        del headers["x-csrf-token"]
    elif kind == "another-session-token":
        headers["x-csrf-token"] = a.SignedIn(world.app, caller.email).csrf
    else:
        headers["x-csrf-token"] = world.other_employee.browser.csrf
    return headers


@pytest.mark.parametrize("kind", FORGERIES)
@pytest.mark.parametrize("route", WRITERS, ids=lambda r: f"{r[0]} {r[1][7:]}")
def test_a_forged_request_changes_nothing(world, route, kind):
    method, path = route
    caller = world.actor(WRITERS[route])
    headers = forged(world, caller, kind)
    before = world.snapshot()

    response = caller.http.request(method, world.url(path), json=world.body(route), headers=headers)

    assert (response.status_code, t.code(response)) == (403, "CSRF_FAILED")
    assert world.snapshot() == before


REVOKED = ["logged-out", "idle-expired", "absolutely-expired", "deactivated", "password-reset",
           "role-changed"]


def revoke(world, actor_name, caller, kind) -> None:
    app = world.app
    if kind == "logged-out":
        replay = a.client(app)
        replay.cookies.set(a.COOKIE, caller.browser.cookie)
        assert replay.post("/api/v1/auth/logout", headers=caller.headers()).status_code == 204
    elif kind == "idle-expired":
        a.age_session(app, caller.browser.token_hash, created=7200, seen=1900, expires_in=3600)
    elif kind == "absolutely-expired":
        a.age_session(app, caller.browser.token_hash, created=30_000, seen=100, expires_in=-1)
    else:
        manager = t.person(app, "admin")
        path = f"/api/v1/users/{caller.id}"
        if kind == "password-reset":
            response = manager.http.post(f"{path}/reset-password", headers=manager.headers(),
                                         json={"temporary_password": "synthetic-temporary-9"})
        else:
            change = {"is_active": False} if kind == "deactivated" else {
                "role": "employee" if ROLE_OF[actor_name] != "employee" else "it_support"}
            response = manager.http.patch(path, json=change, headers=manager.headers())
        assert response.status_code in (200, 204), response.text


@pytest.mark.parametrize("kind", REVOKED)
@pytest.mark.parametrize("route", WRITERS, ids=lambda r: f"{r[0]} {r[1][7:]}")
def test_a_revoked_session_changes_nothing(world, route, kind):
    method, path = route
    actor_name = WRITERS[route]
    caller = world.actor(actor_name)
    revoke(world, actor_name, caller, kind)
    before = world.snapshot()

    response = caller.http.request(method, world.url(path), json=world.body(route), headers=caller.headers())

    assert (response.status_code, t.code(response)) == (401, "UNAUTHENTICATED"), response.text
    assert world.snapshot() == before


@pytest.mark.parametrize("origin", [None, "http://evil.example"], ids=["missing", "foreign"])
def test_sign_in_needs_the_origin_and_creates_no_session_without_it(world, origin):
    before = world.snapshot()
    headers = {} if origin is None else {"origin": origin}

    response = a.client(world.app).post(
        LOGIN[1], json={"email": world.team.admin.email, "password": a.PASSWORD}, headers=headers)

    assert (response.status_code, t.code(response)) == (403, "CSRF_FAILED")
    assert world.snapshot() == before
