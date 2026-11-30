"""Create tickets and ticket_events.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import context, op

from app.db.guard import require_destructive_allowed

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels = None
depends_on = None

_BLANK = r"E' \t\n\r\f\x0B'"
_STATUSES = "'open', 'in_progress', 'resolved', 'closed'"

_EVENT_SHAPE = """CASE event_type
 WHEN 'created' THEN
   from_status IS NULL AND to_status = 'open' AND from_assignee_id IS NULL
   AND to_assignee_id IS NULL AND ticket_version = 1 AND note IS NULL
 WHEN 'assigned' THEN
   ticket_version > 1 AND from_status IS NOT NULL AND from_status = to_status
   AND to_status IN ('open','in_progress','resolved')
   AND to_assignee_id IS NOT NULL
   AND to_assignee_id IS DISTINCT FROM from_assignee_id
   AND (to_status = 'open' OR from_assignee_id IS NOT NULL)
 WHEN 'unassigned' THEN
   ticket_version > 1 AND from_status IS NOT NULL
   AND from_status IN ('open','in_progress') AND to_status = 'open'
   AND from_assignee_id IS NOT NULL AND to_assignee_id IS NULL
 WHEN 'status_changed' THEN
   ticket_version > 1 AND from_status IS NOT NULL
   AND (from_status, to_status) IN (('open','in_progress'),('in_progress','resolved'),
       ('resolved','in_progress'),('resolved','closed'),('open','closed'),('closed','open'))
   AND CASE WHEN from_status = 'closed' THEN to_assignee_id IS NULL
            ELSE from_assignee_id IS NOT DISTINCT FROM to_assignee_id END
   AND (to_status NOT IN ('in_progress','resolved') OR to_assignee_id IS NOT NULL)
   AND (NOT (to_status = 'resolved' OR from_status = 'closed'
             OR (from_status, to_status) IN (('resolved','in_progress'),('open','closed')))
        OR note IS NOT NULL)
 ELSE false END"""


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False)


def _time(name: str, *, nullable: bool = False, default_now: bool = False) -> sa.Column:
    default = sa.text("now()") if default_now else None
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=default)


def _check(table: str, name: str, expression: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(expression, name=op.f(f"ck_{table}_{name}"))


def _fk(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=op.f(f"fk_{table}_{column}"), ondelete="RESTRICT"
    )


def upgrade() -> None:
    t = "tickets"
    op.create_table(
        t,
        _id(),
        sa.Column("title", sa.String(150), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("priority", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'open'")),
        sa.Column("requester_id", sa.BigInteger, nullable=False),
        sa.Column("assignee_id", sa.BigInteger, nullable=True),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        _time("created_at", default_now=True),
        _time("updated_at", default_now=True),
        _time("resolved_at", nullable=True),
        _time("closed_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tickets")),
        _fk(t, "requester_id", "users"),
        _fk(t, "assignee_id", "users"),
        _check(t, "title_length", f"char_length(btrim(title, {_BLANK})) BETWEEN 5 AND 150"),
        _check(t, "description_length", f"char_length(btrim(description, {_BLANK})) BETWEEN 10 AND 5000"),
        _check(t, "priority_valid", "priority IN ('low', 'medium', 'high', 'urgent')"),
        _check(t, "status_valid", f"status IN ({_STATUSES})"),
        _check(t, "version_positive", "version > 0"),
        _check(t, "active_work_has_assignee",
               "status NOT IN ('in_progress', 'resolved') OR assignee_id IS NOT NULL"),
        _check(t, "unresolved_has_no_resolved_at",
               "status NOT IN ('open', 'in_progress') OR resolved_at IS NULL"),
        _check(t, "resolved_has_resolved_at", "status <> 'resolved' OR resolved_at IS NOT NULL"),
        _check(t, "closed_matches_closed_at", "(status = 'closed') = (closed_at IS NOT NULL)"),
        _check(t, "resolved_at_has_assignee", "resolved_at IS NULL OR assignee_id IS NOT NULL"),
        _check(t, "updated_after_created", "updated_at >= created_at"),
        _check(t, "resolved_at_in_range", "resolved_at BETWEEN created_at AND updated_at"),
        _check(t, "closed_at_in_range", "closed_at BETWEEN created_at AND updated_at"),
        _check(t, "closed_after_resolved", "closed_at >= resolved_at"),
    )
    op.create_index("ix_tickets_requester_id_created_at", t, ["requester_id", sa.text("created_at DESC")])
    op.create_index("ix_tickets_assignee_id_status", t, ["assignee_id", "status"])
    op.create_index("ix_tickets_status_created_at", t, ["status", sa.text("created_at DESC")])

    e = "ticket_events"
    op.create_table(
        e,
        _id(),
        sa.Column("ticket_id", sa.BigInteger, nullable=False),
        sa.Column("actor_id", sa.BigInteger, nullable=False),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("from_status", sa.Text, nullable=True),
        sa.Column("to_status", sa.Text, nullable=False),
        sa.Column("from_assignee_id", sa.BigInteger, nullable=True),
        sa.Column("to_assignee_id", sa.BigInteger, nullable=True),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("ticket_version", sa.Integer, nullable=False),
        _time("created_at", default_now=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticket_events")),
        _fk(e, "ticket_id", "tickets"),
        _fk(e, "actor_id", "users"),
        _fk(e, "from_assignee_id", "users"),
        _fk(e, "to_assignee_id", "users"),
        sa.UniqueConstraint("ticket_id", "ticket_version",
                            name=op.f("uq_ticket_events_ticket_id_ticket_version")),
        _check(e, "event_type_valid",
               "event_type IN ('created', 'assigned', 'unassigned', 'status_changed')"),
        _check(e, "from_status_valid", f"from_status IN ({_STATUSES})"),
        _check(e, "to_status_valid", f"to_status IN ({_STATUSES})"),
        _check(e, "note_not_blank", f"btrim(note, {_BLANK}) <> ''"),
        _check(e, "ticket_version_positive", "ticket_version > 0"),
        _check(e, "event_shape", _EVENT_SHAPE),
    )

    role = context.config.attributes["app_role"]  # allow-listed by the guard
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE tickets TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT ON TABLE ticket_events TO "{role}"')


def downgrade() -> None:
    require_destructive_allowed(context.config.attributes["app_env"])
    op.drop_table("ticket_events")
    op.drop_table("tickets")
