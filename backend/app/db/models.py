"""Database tables: users, sessions, tickets and ticket_events.

These mirror the migrations. Change the schema by adding a migration, never by editing a shared one.
Times are timestamptz. The database checks are a backstop; the API will validate input as well.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

ROLES = ("employee", "it_support", "admin")
PRIORITIES = ("low", "medium", "high", "urgent")
STATUSES = ("open", "in_progress", "resolved", "closed")
EVENT_TYPES = ("created", "assigned", "unassigned", "status_changed")

# Characters treated as blank: space, tab, newline, carriage return, form feed, vertical tab.
_BLANK = r"E' \t\n\r\f\x0B'"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        }
    )


def _id() -> Mapped[int]:
    return mapped_column(BigInteger, Identity(always=True), primary_key=True)


def _time(*, nullable: bool = False, default_now: bool = False) -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True),
        nullable=nullable,
        server_default=func.now() if default_now else None,
    )


def _user_ref(*, nullable: bool = False) -> Mapped[int]:
    return mapped_column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=nullable)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = _id()
    email: Mapped[str] = mapped_column(String(254))
    full_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    failed_login_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None] = _time(nullable=True)
    deactivated_at: Mapped[datetime | None] = _time(nullable=True)
    created_at: Mapped[datetime] = _time(default_now=True)
    updated_at: Mapped[datetime] = _time(default_now=True)

    __table_args__ = (
        UniqueConstraint("email"),
        CheckConstraint("email = lower(btrim(email)) AND email <> ''", name="email_normalized"),
        CheckConstraint(f"btrim(full_name, {_BLANK}) <> ''", name="full_name_not_blank"),
        CheckConstraint("password_hash <> ''", name="password_hash_not_empty"),
        CheckConstraint(_in("role", ROLES), name="role_valid"),
        CheckConstraint("failed_login_count >= 0", name="failed_login_count_not_negative"),
        CheckConstraint("is_active = (deactivated_at IS NULL)", name="active_matches_deactivated"),
        CheckConstraint("deactivated_at >= created_at", name="deactivated_after_created"),
        CheckConstraint("updated_at >= created_at", name="updated_after_created"),
    )


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[int] = _id()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    csrf_token: Mapped[str] = mapped_column(Text)
    # No defaults: all three are set from one clock reading when a session is created.
    created_at: Mapped[datetime] = _time()
    last_seen_at: Mapped[datetime] = _time()
    expires_at: Mapped[datetime] = _time()

    __table_args__ = (
        UniqueConstraint("token_hash"),
        Index(None, "user_id"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
        CheckConstraint("char_length(csrf_token) >= 43", name="csrf_token_length"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        CheckConstraint("last_seen_at BETWEEN created_at AND expires_at", name="last_seen_in_range"),
    )


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = _id()
    title: Mapped[str] = mapped_column(String(150))
    description: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    requester_id: Mapped[int] = _user_ref()
    assignee_id: Mapped[int | None] = _user_ref(nullable=True)
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_at: Mapped[datetime] = _time(default_now=True)
    updated_at: Mapped[datetime] = _time(default_now=True)
    resolved_at: Mapped[datetime | None] = _time(nullable=True)
    closed_at: Mapped[datetime | None] = _time(nullable=True)

    __table_args__ = (
        CheckConstraint(
            f"char_length(btrim(title, {_BLANK})) BETWEEN 5 AND 150", name="title_length"
        ),
        CheckConstraint(
            f"char_length(btrim(description, {_BLANK})) BETWEEN 10 AND 5000",
            name="description_length",
        ),
        CheckConstraint(_in("priority", PRIORITIES), name="priority_valid"),
        CheckConstraint(_in("status", STATUSES), name="status_valid"),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(
            "status NOT IN ('in_progress', 'resolved') OR assignee_id IS NOT NULL",
            name="active_work_has_assignee",
        ),
        CheckConstraint(
            "status NOT IN ('open', 'in_progress') OR resolved_at IS NULL",
            name="unresolved_has_no_resolved_at",
        ),
        CheckConstraint(
            "status <> 'resolved' OR resolved_at IS NOT NULL", name="resolved_has_resolved_at"
        ),
        CheckConstraint("(status = 'closed') = (closed_at IS NOT NULL)", name="closed_matches_closed_at"),
        CheckConstraint(
            "resolved_at IS NULL OR assignee_id IS NOT NULL", name="resolved_at_has_assignee"
        ),
        CheckConstraint("updated_at >= created_at", name="updated_after_created"),
        CheckConstraint("resolved_at BETWEEN created_at AND updated_at", name="resolved_at_in_range"),
        CheckConstraint("closed_at BETWEEN created_at AND updated_at", name="closed_at_in_range"),
        CheckConstraint("closed_at >= resolved_at", name="closed_after_resolved"),
    )


Index("ix_tickets_requester_id_created_at", Ticket.requester_id, Ticket.created_at.desc())
Index("ix_tickets_assignee_id_status", Ticket.assignee_id, Ticket.status)
Index("ix_tickets_status_created_at", Ticket.status, Ticket.created_at.desc())


# Which event rows are possible. NULL tests are explicit because a CHECK passes on NULL.
EVENT_SHAPE = """CASE event_type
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


class TicketEvent(Base):
    """Append-only history: the application role may insert and read, never change."""

    __tablename__ = "ticket_events"

    id: Mapped[int] = _id()
    ticket_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tickets.id", ondelete="RESTRICT"))
    actor_id: Mapped[int] = _user_ref()
    event_type: Mapped[str] = mapped_column(Text)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    from_assignee_id: Mapped[int | None] = _user_ref(nullable=True)
    to_assignee_id: Mapped[int | None] = _user_ref(nullable=True)
    note: Mapped[str | None] = mapped_column(String(500))
    ticket_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _time(default_now=True)

    __table_args__ = (
        UniqueConstraint("ticket_id", "ticket_version"),
        CheckConstraint(_in("event_type", EVENT_TYPES), name="event_type_valid"),
        CheckConstraint(_in("from_status", STATUSES), name="from_status_valid"),
        CheckConstraint(_in("to_status", STATUSES), name="to_status_valid"),
        CheckConstraint(f"btrim(note, {_BLANK}) <> ''", name="note_not_blank"),
        CheckConstraint("ticket_version > 0", name="ticket_version_positive"),
        CheckConstraint(EVENT_SHAPE, name="event_shape"),
    )
