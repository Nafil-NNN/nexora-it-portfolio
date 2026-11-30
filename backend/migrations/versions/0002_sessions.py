"""Create sessions.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import context, op

from app.db.guard import require_destructive_allowed

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels = None
depends_on = None


def _time(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def _check(name: str, expression: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(expression, name=op.f(f"ck_sessions_{name}"))


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger, nullable=False),
        sa.Column("token_hash", sa.LargeBinary, nullable=False),
        sa.Column("csrf_token", sa.Text, nullable=False),
        _time("created_at"),
        _time("last_seen_at"),
        _time("expires_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_sessions_user_id"), ondelete="CASCADE"
        ),
        sa.UniqueConstraint("token_hash", name=op.f("uq_sessions_token_hash")),
        _check("token_hash_length", "octet_length(token_hash) = 32"),
        _check("csrf_token_length", "char_length(csrf_token) >= 43"),
        _check("expires_after_created", "expires_at > created_at"),
        _check("last_seen_in_range", "last_seen_at BETWEEN created_at AND expires_at"),
    )
    op.create_index(op.f("ix_sessions_user_id"), "sessions", ["user_id"])
    role = context.config.attributes["app_role"]  # allow-listed by the guard
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE sessions TO "{role}"')


def downgrade() -> None:
    require_destructive_allowed(context.config.attributes["app_env"])
    op.drop_table("sessions")
