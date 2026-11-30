"""Every combination of event values: the database must agree with the rules in plain Python."""

from itertools import product

from sqlalchemy.exc import DBAPIError

from db_tests.support import add_event, add_ticket, add_user, rolled_back

STATUSES = ["open", "in_progress", "resolved", "closed"]
# status change -> is a note required?
TRANSITIONS = {
    ("open", "in_progress"): False,
    ("in_progress", "resolved"): True,
    ("resolved", "in_progress"): True,
    ("resolved", "closed"): False,
    ("open", "closed"): True,
    ("closed", "open"): True,
}


def allowed(kind, before, after, old, new, version, note) -> bool:
    if kind == "created":
        return (before, after, old, new, version, note) == (None, "open", None, None, 1, None)
    if version <= 1 or before is None:
        return False
    if kind == "assigned":
        if before != after or after == "closed" or new is None or new == old:
            return False
        return after == "open" or old is not None
    if kind == "unassigned":
        return before in ("open", "in_progress") and after == "open" and old is not None and new is None
    if (before, after) not in TRANSITIONS:
        return False
    if before == "closed":
        if new is not None:  # reopening a closed ticket clears the assignee
            return False
    elif old != new:
        return False
    if after in ("in_progress", "resolved") and new is None:
        return False
    return note is not None or not TRANSITIONS[(before, after)]


def test_event_shape_matches_the_rules(app, migrated):
    with rolled_back(app) as connection:
        actor = add_user(connection)
        first, second = add_user(connection, role="it_support"), add_user(connection, role="it_support")
        ticket = add_ticket(connection, actor)
        people = [None, first, second]
        cases = product(
            ["created", "assigned", "unassigned", "status_changed"],
            [None, *STATUSES], STATUSES, people, people, [1, 2], [None, "Synthetic note"],
        )
        wrong, accepted, total = [], 0, 0
        for kind, before, after, old, new, version, note in cases:
            total += 1
            savepoint = connection.begin_nested()
            try:
                add_event(connection, ticket, actor, event_type=kind, from_status=before, to_status=after,
                          from_assignee_id=old, to_assignee_id=new, ticket_version=version, note=note)
                stored = True
            except DBAPIError as error:
                assert error.orig.sqlstate == "23514", error.orig
                stored = False
            savepoint.rollback()
            accepted += stored
            if stored != allowed(kind, before, after, old, new, version, note):
                wrong.append((kind, before, after, old, new, version, note, stored))
    assert total == 2880
    assert accepted > 0
    assert wrong == [], f"{len(wrong)} disagreements, first: {wrong[:5]}"
