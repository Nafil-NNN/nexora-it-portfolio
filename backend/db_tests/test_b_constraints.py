"""The database rejects bad rows. All work runs as the application role and is rolled back."""

from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.db.models import Base, Session, Ticket, User
from db_tests.support import (
    NOW, add_event, add_session, add_ticket, add_user, rolled_back,
)

H1, H2 = NOW + timedelta(hours=1), NOW + timedelta(hours=2)
EARLIER, LATER = NOW - timedelta(hours=1), NOW + timedelta(hours=9)


@pytest.fixture
def work(app, migrated):
    """An open transaction with two users and one ticket already in it."""
    with rolled_back(app) as connection:
        ids = {"user": add_user(connection), "support": add_user(connection, role="it_support")}
        ids["ticket"] = add_ticket(connection, ids["user"])
        yield connection, ids


def rejected(connection, action, sqlstate, names=None, column=None):
    savepoint = connection.begin_nested()
    with pytest.raises(DBAPIError) as caught:
        action()
    savepoint.rollback()
    error = caught.value.orig
    assert error.sqlstate == sqlstate, error
    if names is not None:
        assert error.diag.constraint_name in names, error
    if column is not None:
        assert error.diag.column_name == column, error


def build(connection, ids, table, changes):
    changes = {k: (ids[v[1:]] if isinstance(v, str) and v.startswith("$") else v) for k, v in changes.items()}
    if table == "users":
        return add_user(connection, **changes)
    if table == "sessions":
        return add_session(connection, changes.pop("user_id", ids["user"]), **changes)
    if table == "tickets":
        return add_ticket(connection, changes.pop("requester_id", ids["user"]), **changes)
    ticket = changes.pop("ticket_id", ids["ticket"])
    return add_event(connection, ticket, changes.pop("actor_id", ids["user"]), **changes)


def test_valid_rows_use_defaults_and_need_no_sequence_grant(work):
    connection, ids = work
    session = add_session(connection, ids["user"])
    event = add_event(connection, ids["ticket"], ids["user"])
    assert session and event

    user = connection.execute(select(User.__table__).where(User.id == ids["user"])).one()
    assert (user.is_active, user.must_change_password, user.failed_login_count) == (True, True, 0)
    ticket = connection.execute(select(Ticket.__table__).where(Ticket.id == ids["ticket"])).one()
    assert (ticket.status, ticket.version, ticket.assignee_id) == ("open", 1, None)
    assert connection.execute(select(Session.__table__).where(Session.id == session)).one()


NOT_NULL = [
    (table.name, column.name)
    for table in Base.metadata.sorted_tables
    for column in table.columns
    if not column.nullable and not column.primary_key
]


@pytest.mark.parametrize("table,column", NOT_NULL, ids=[f"{t}.{c}" for t, c in NOT_NULL])
def test_not_null_columns_reject_null(work, table, column):
    connection, ids = work
    changes = {column: None}
    if table == "ticket_events":
        changes.setdefault("ticket_version", 1)
    # A NOT NULL failure (23502), or the event shape check, which also refuses a missing value.
    savepoint = connection.begin_nested()
    with pytest.raises(DBAPIError) as caught:
        build(connection, ids, table, changes)
    savepoint.rollback()
    error = caught.value.orig
    if error.sqlstate == "23514":
        assert table == "ticket_events" and error.diag.constraint_name == "ck_ticket_events_event_shape"
    else:
        assert (error.sqlstate, error.diag.column_name) == ("23502", column), error


def closed(**changes):
    base = {"status": "closed", "assignee_id": "$support", "resolved_at": H1, "closed_at": H2}
    return base | changes


# (table, changed values, constraint expected to refuse them)
CHECKS = [
    ("users", {"email": "Upper@example.com"}, "ck_users_email_normalized"),
    ("users", {"email": " padded@example.com "}, "ck_users_email_normalized"),
    ("users", {"email": ""}, "ck_users_email_normalized"),
    ("users", {"full_name": " \t\n "}, "ck_users_full_name_not_blank"),
    ("users", {"password_hash": ""}, "ck_users_password_hash_not_empty"),
    ("users", {"role": "manager"}, "ck_users_role_valid"),
    ("users", {"failed_login_count": -1}, "ck_users_failed_login_count_not_negative"),
    ("users", {"is_active": False}, "ck_users_active_matches_deactivated"),
    ("users", {"deactivated_at": H1}, "ck_users_active_matches_deactivated"),
    ("users", {"is_active": False, "deactivated_at": EARLIER}, "ck_users_deactivated_after_created"),
    ("users", {"updated_at": EARLIER}, "ck_users_updated_after_created"),
    ("sessions", {"token_hash": b"x" * 31}, "ck_sessions_token_hash_length"),
    ("sessions", {"token_hash": b"x" * 33}, "ck_sessions_token_hash_length"),
    ("sessions", {"csrf_token": "c" * 42}, "ck_sessions_csrf_token_length"),
    ("sessions", {"expires_at": NOW}, "ck_sessions_expires_after_created"),
    ("sessions", {"last_seen_at": EARLIER}, "ck_sessions_last_seen_in_range"),
    ("sessions", {"last_seen_at": LATER}, "ck_sessions_last_seen_in_range"),
    ("tickets", {"title": "abcd"}, "ck_tickets_title_length"),
    ("tickets", {"title": "  abcd \t\n "}, "ck_tickets_title_length"),
    ("tickets", {"description": "too short"}, "ck_tickets_description_length"),
    ("tickets", {"description": " " * 20}, "ck_tickets_description_length"),
    ("tickets", {"description": "d" * 5001}, "ck_tickets_description_length"),
    ("tickets", {"priority": "critical"}, "ck_tickets_priority_valid"),
    ("tickets", {"status": "cancelled"}, "ck_tickets_status_valid"),
    ("tickets", {"version": 0}, "ck_tickets_version_positive"),
    ("tickets", {"status": "in_progress"}, "ck_tickets_active_work_has_assignee"),
    ("tickets", {"assignee_id": "$support", "resolved_at": H1}, "ck_tickets_unresolved_has_no_resolved_at"),
    ("tickets", {"status": "resolved", "assignee_id": "$support"}, "ck_tickets_resolved_has_resolved_at"),
    ("tickets", {"status": "closed"}, "ck_tickets_closed_matches_closed_at"),
    ("tickets", {"closed_at": H1}, "ck_tickets_closed_matches_closed_at"),
    ("tickets", closed(assignee_id=None), "ck_tickets_resolved_at_has_assignee"),
    ("tickets", {"updated_at": EARLIER}, "ck_tickets_updated_after_created"),
    ("tickets", closed(resolved_at=EARLIER), "ck_tickets_resolved_at_in_range"),
    ("tickets", closed(closed_at=LATER), "ck_tickets_closed_at_in_range"),
    ("tickets", closed(resolved_at=H2, closed_at=H1), "ck_tickets_closed_after_resolved"),
    ("ticket_events", {"note": " \n\t "}, "ck_ticket_events_note_not_blank"),
]

# These cannot be broken alone: the event shape check refuses the same row and is reported instead.
OVERLAPPING = [
    ({"event_type": "deleted"}, "ck_ticket_events_event_type_valid"),
    ({"event_type": "assigned", "from_status": "x", "to_status": "x", "ticket_version": 2},
     "ck_ticket_events_from_status_valid"),
    ({"to_status": "x"}, "ck_ticket_events_to_status_valid"),
    ({"ticket_version": 0}, "ck_ticket_events_ticket_version_positive"),
]


@pytest.mark.parametrize("table,changes,constraint", CHECKS)
def test_check_constraints_reject_bad_rows(work, table, changes, constraint):
    connection, ids = work
    if table == "ticket_events":
        changes = {"event_type": "status_changed", "from_status": "open", "to_status": "in_progress",
                   "from_assignee_id": "$support", "to_assignee_id": "$support",
                   "ticket_version": 2} | changes
    rejected(connection, lambda: build(connection, ids, table, dict(changes)), "23514", {constraint})


@pytest.mark.parametrize("changes,constraint", OVERLAPPING)
def test_overlapping_event_checks_reject_bad_rows(work, changes, constraint):
    connection, ids = work
    rejected(connection, lambda: build(connection, ids, "ticket_events", dict(changes)), "23514",
             {constraint, "ck_ticket_events_event_shape"})


def test_every_check_constraint_has_a_case(owner, migrated):
    with owner.connect() as connection:
        existing = set(connection.execute(text(
            "SELECT conname FROM pg_constraint WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
        )).scalars())
    covered = {c for _, _, c in CHECKS} | {c for _, c in OVERLAPPING} | {"ck_ticket_events_event_shape"}
    assert existing == covered


TOO_LONG = [
    ("users", {"email": "e" * 243 + "@example.com"}),
    ("users", {"full_name": "n" * 101}),
    ("tickets", {"title": "t" * 151}),
    ("ticket_events", {"event_type": "status_changed", "from_status": "open", "to_status": "closed",
                       "ticket_version": 2, "note": "n" * 501}),
]


@pytest.mark.parametrize("table,changes", TOO_LONG, ids=["email", "full_name", "title", "note"])
def test_length_limits(work, table, changes):
    connection, ids = work
    rejected(connection, lambda: build(connection, ids, table, dict(changes)), "22001")


def test_unique_values(work):
    connection, ids = work
    add_user(connection, email="same@example.com")
    rejected(connection, lambda: add_user(connection, email="same@example.com"), "23505", {"uq_users_email"})
    add_session(connection, ids["user"], token_hash=b"t" * 32)
    rejected(connection, lambda: add_session(connection, ids["user"], token_hash=b"t" * 32),
             "23505", {"uq_sessions_token_hash"})
    add_event(connection, ids["ticket"], ids["user"])
    rejected(connection, lambda: add_event(connection, ids["ticket"], ids["user"]),
             "23505", {"uq_ticket_events_ticket_id_ticket_version"})


FOREIGN_KEYS = [
    ("sessions", "user_id", {}),
    ("tickets", "requester_id", {}),
    ("tickets", "assignee_id", {}),
    ("ticket_events", "ticket_id", {}),
    ("ticket_events", "actor_id", {}),
    ("ticket_events", "from_assignee_id",
     {"event_type": "unassigned", "from_status": "open", "ticket_version": 2}),
    ("ticket_events", "to_assignee_id",
     {"event_type": "assigned", "from_status": "open", "ticket_version": 2}),
]


@pytest.mark.parametrize("table,column,extra", FOREIGN_KEYS, ids=[f"{t}.{c}" for t, c, _ in FOREIGN_KEYS])
def test_references_must_exist(work, table, column, extra):
    connection, ids = work
    changes = extra | {column: 10**12}
    rejected(connection, lambda: build(connection, ids, table, dict(changes)), "23503",
             {f"fk_{table}_{column}"})


def test_history_restricts_deletes_and_sessions_cascade(owner, migrated):
    with rolled_back(owner) as connection:
        requester, other = add_user(connection), add_user(connection)
        ticket = add_ticket(connection, requester)
        add_event(connection, ticket, requester)
        rejected(connection, lambda: connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": requester}),
                 "23001")
        rejected(connection, lambda: connection.execute(text("DELETE FROM tickets WHERE id = :i"), {"i": ticket}),
                 "23001")
        add_session(connection, other)
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": other})
        left = connection.execute(text("SELECT count(*) FROM sessions WHERE user_id = :i"), {"i": other})
        assert left.scalar_one() == 0
