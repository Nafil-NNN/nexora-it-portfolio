"""Create users.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import context, op

from app.db.guard import require_destructive_allowed

revision: str = "0001"
down_revision: str | None = None
branch_labels = None
depends_on = None

_BLANK = r"E' \t\n\r\f\x0B'"


def _time(name: str, *, nullable: bool = False, default_now: bool = False) -> sa.Column:
    default = sa.text("now()") if default_now else None
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=default)


def _check(name: str, expression: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(expression, name=op.f(f"ck_users_{name}"))


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("full_name", sa.String(100), nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("must_change_password", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("failed_login_count", sa.Integer, nullable=False, server_default=sa.text("0")),
        _time("locked_until", nullable=True),
        _time("deactivated_at", nullable=True),
        _time("created_at", default_now=True),
        _time("updated_at", default_now=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
        _check("email_normalized", "email = lower(btrim(email)) AND email <> ''"),
        _check("full_name_not_blank", f"btrim(full_name, {_BLANK}) <> ''"),
        _check("password_hash_not_empty", "password_hash <> ''"),
        _check("role_valid", "role IN ('employee', 'it_support', 'admin')"),
        _check("failed_login_count_not_negative", "failed_login_count >= 0"),
        _check("active_matches_deactivated", "is_active = (deactivated_at IS NULL)"),
        _check("deactivated_after_created", "deactivated_at >= created_at"),
        _check("updated_after_created", "updated_at >= created_at"),
    )
    role = context.config.attributes["app_role"]  # allow-listed by the guard
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE users TO "{role}"')


def downgrade() -> None:
    require_destructive_allowed(context.config.attributes["app_env"])
    op.drop_table("users")
