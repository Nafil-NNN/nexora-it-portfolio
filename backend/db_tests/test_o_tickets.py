"""Create, read and list tickets, and who may do what."""

import json

import pytest

from db_tests import auth_support as a
from db_tests import ticket_support as t

FIELDS = {"id", "title", "description", "priority", "status", "requester", "assignee", "version",
          "created_at", "updated_at", "resolved_at", "closed_at"}


@pytest.fixture
def team(app_under_test):
    return t.team(app_under_test)


def test_creating_a_ticket(team):
    app = team.app

    response = team.employee.create(title="  Printer is offline  ", priority="urgent")

    assert response.status_code == 201
    body = response.json()
    assert set(body) == FIELDS
    assert body["title"] == "Printer is offline" and body["priority"] == "urgent"
    assert (body["status"], body["version"], body["assignee"]) == ("open", 1, None)
    assert body["requester"] == {"id": team.employee.id, "full_name": "Synthetic Person"}
    assert body["created_at"] == body["updated_at"] and body["created_at"].endswith("Z")
    assert body["resolved_at"] is None and body["closed_at"] is None
    (event,) = t.events(app, body["id"])
    assert (event.event_type, event.from_status, event.to_status, event.ticket_version) == (
        "created", None, "open", 1)
    assert (event.actor_id, event.from_assignee_id, event.to_assignee_id, event.note) == (
        team.employee.id, None, None, None)
    assert event.created_at == t.row(app, body["id"]).created_at
    assert t.ok(team.employee.get(body["id"])) == body


@pytest.mark.parametrize("change", [{"title": "abcd"}, {"description": "short"}, {"priority": "highest"},
                                    {"requester_id": 1}, {"status": "closed"}, {"assignee_id": 1}])
def test_invalid_or_forced_fields_create_nothing(team, change):
    response = team.employee.create(**change)

    assert (response.status_code, t.code(response)) == (422, "VALIDATION_ERROR")
    assert t.counts(team.app) == (0, 0)


def test_a_full_length_description_is_accepted_even_as_escaped_json(team):
    body = json.dumps(t.GOOD | {"description": "\U0001F600" * 5000})  # about 60 KB
    headers = team.employee.headers(**{"content-type": "application/json"})

    response = team.employee.http.post(t.TICKETS, content=body.encode(), headers=headers)
    too_big = team.employee.http.post(t.TICKETS, content=b" " * 70_000, headers=headers)

    assert response.status_code == 201 and len(response.json()["description"]) == 5000
    assert too_big.status_code == 422 and t.counts(team.app) == (1, 1)


@pytest.mark.parametrize("text", ["<script>alert(1)</script> and more", "'; DROP TABLE tickets; --",
                                  "%s %(id)s {0} \\ $1 :param", "Zażółć gęślą jaźń — 中文测试内容"])
def test_user_text_is_stored_and_returned_literally(team, text):
    created = t.ok(team.employee.create(title=text, description=text))

    response = team.admin.get(created["id"])

    assert (response.json()["title"], response.json()["description"]) == (text, text)
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-content-type-options"] == "nosniff"


# Role matrix.

ACTORS = ["anonymous", "owner", "other-employee", "assigned-support", "other-support", "admin"]
EXPECTED = {  # in ACTORS order
    "get": [401, 200, 404, 200, 404, 200],
    "create": [401, 201, 201, 403, 403, 403],
    "assign": [401, 403, 403, 403, 403, 200],
    "status": [401, 403, 403, 200, 404, 200],
}


@pytest.mark.parametrize("endpoint", EXPECTED)
@pytest.mark.parametrize("actor", ACTORS)
def test_role_and_ownership_matrix(team, actor, endpoint):
    app = team.app
    ticket = team.ticket(assigned=True)
    second_support = t.person(app, "it_support")
    people = {
        "owner": team.employee, "other-employee": t.person(app, "employee"),
        "assigned-support": team.support, "other-support": t.person(app, "it_support"), "admin": team.admin,
    }
    requests = {
        "get": ("get", f"{t.TICKETS}/{ticket['id']}", None),
        "create": ("post", t.TICKETS, t.GOOD),
        "assign": ("put", f"{t.TICKETS}/{ticket['id']}/assignee",
                   {"assignee_id": second_support.id, "version": ticket["version"]}),
        "status": ("post", f"{t.TICKETS}/{ticket['id']}/status",
                   {"status": "in_progress", "version": ticket["version"], "note": None}),
    }
    method, path, body = requests[endpoint]
    who = people.get(actor)
    http = who.http if who else a.client(app)
    headers = who.headers() if who else {"origin": a.ORIGIN}
    before, counts = t.row(app, ticket["id"]), t.counts(app)

    response = http.request(method, path, json=body, headers=headers)

    expected = EXPECTED[endpoint][ACTORS.index(actor)]
    assert response.status_code == expected, response.text
    if expected >= 400:
        assert t.row(app, ticket["id"]) == before and t.counts(app) == counts


@pytest.mark.parametrize("role", ["employee", "it_support", "admin"])
def test_a_temporary_password_blocks_every_ticket_endpoint(team, role):
    app = team.app
    ticket = team.ticket(assigned=True)
    who = t.person(app, role, must_change_password=True)
    before = t.counts(app)

    responses = [who.listing(), who.get(ticket["id"]), who.create(),
                 who.assign(ticket["id"], None, ticket["version"]),
                 who.status(ticket["id"], "in_progress", ticket["version"])]

    assert [(r.status_code, t.code(r)) for r in responses] == [(403, "PASSWORD_CHANGE_REQUIRED")] * 5
    assert t.counts(app) == before


def test_a_ticket_out_of_scope_looks_exactly_like_a_missing_one(team):
    ticket = team.ticket(assigned=True)
    for role in ["employee", "it_support"]:
        outsider = t.person(team.app, role)
        theirs, missing = outsider.get(ticket["id"]), outsider.get(999999)
        assert (theirs.status_code, theirs.text) == (404, missing.text)
        if role == "it_support":
            changes = [outsider.status(i, "in_progress", 2) for i in (ticket["id"], 999999)]
            assert changes[0].status_code == 404 and changes[0].text == changes[1].text


def test_role_then_visibility_then_input(team):
    ticket = team.ticket(assigned=True)
    outsider = t.person(team.app, "it_support")

    def junk(who, ticket_id, method="post", tail="status"):
        return who.http.request(method, f"{t.TICKETS}/{ticket_id}/{tail}", content=b"junk",
                                headers=who.headers(**{"content-type": "application/json"}))

    assert junk(team.employee, ticket["id"]).status_code == 403
    assert junk(team.support, ticket["id"], "put", "assignee").status_code == 403
    assert junk(outsider, ticket["id"]).status_code == 404
    assert junk(team.admin, 999999).status_code == 404
    assert junk(team.admin, 999999, "put", "assignee").status_code == 404
    assert junk(team.support, ticket["id"]).status_code == 422
    for bad in ["0", "-1", "abc", str(2**63)]:
        assert team.admin.get(bad).status_code == 422


@pytest.mark.parametrize("endpoint", ["create", "assign", "status"])
@pytest.mark.parametrize("headers", [{"x-csrf-token": ""}, {"x-csrf-token": "c" * 43},
                                     {"origin": "http://evil.example"}],
                         ids=["no-token", "wrong-token", "foreign-origin"])
def test_every_ticket_change_needs_origin_and_csrf(team, endpoint, headers):
    ticket = team.ticket(assigned=True)
    method, path, body, who = {
        "create": ("post", t.TICKETS, t.GOOD, team.employee),
        "assign": ("put", f"{t.TICKETS}/{ticket['id']}/assignee",
                   {"assignee_id": None, "version": ticket["version"]}, team.admin),
        "status": ("post", f"{t.TICKETS}/{ticket['id']}/status",
                   {"status": "in_progress", "version": ticket["version"], "note": None}, team.admin),
    }[endpoint]
    before = t.counts(team.app)

    response = who.http.request(method, path, json=body, headers=who.headers(**headers))

    assert (response.status_code, t.code(response)) == (403, "CSRF_FAILED")
    assert t.counts(team.app) == before


def test_lists_are_scoped_filtered_paged_and_newest_first(team):
    app = team.app
    other = t.person(app, "employee")
    mine = [t.ok(team.employee.create(priority=p))["id"] for p in ["low", "high", "high"]]
    theirs = t.ok(other.create(priority="high"))["id"]
    t.ok(team.admin.assign(mine[0], team.support.id, 1))
    t.ok(team.admin.assign(theirs, team.support.id, 1))
    t.ok(team.admin.status(theirs, "in_progress", 2))

    def ids(who, query=""):
        return [i["id"] for i in t.ok(who.listing(query))["items"]]

    assert ids(team.employee) == list(reversed(mine))
    assert ids(other) == [theirs]
    assert ids(team.support) == [theirs, mine[0]]
    assert ids(team.admin) == [theirs, *reversed(mine)]
    assert ids(t.person(app, "it_support")) == []
    assert ids(team.admin, "?priority=high") == [theirs, mine[2], mine[1]]
    assert ids(team.admin, "?status=in_progress") == [theirs]
    assert ids(team.employee, "?status=open&priority=low") == [mine[0]]
    assert ids(team.employee, "?priority=urgent") == []
    pages = [t.ok(team.admin.listing(f"?page={n}&page_size=3")) for n in (1, 2, 3)]
    assert [i["id"] for p in pages for i in p["items"]] == [theirs, *reversed(mine)]
    assert [p["total"] for p in pages] == [4, 4, 4] and pages[2]["items"] == []
    assert t.ok(team.support.listing())["total"] == 2
    first = t.ok(team.admin.listing())["items"][0]
    assert set(first) == FIELDS
    assert first["assignee"] == {"id": team.support.id, "full_name": "Synthetic Person"}


@pytest.mark.parametrize("query", ["?page=0", "?page_size=101", "?status=done", "?priority=p1",
                                   "?requester_id=1", "?page=1&page=2"])
def test_bad_list_parameters_are_422(team, query):
    response = team.admin.listing(query)

    assert (response.status_code, t.code(response)) == (422, "VALIDATION_ERROR")


def test_history_and_notes_are_never_exposed(team):
    ticket = team.ticket("closed")

    for who in [team.employee, team.support, team.admin]:
        text = who.get(ticket["id"]).text + who.listing().text
        assert "Synthetic note" not in text and "event" not in text
