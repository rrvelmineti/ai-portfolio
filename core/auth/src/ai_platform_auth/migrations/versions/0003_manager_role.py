"""A ``manager`` role between analyst and admin (ADR 0021).

A manager makes the business decisions (sign-off, letters, accepting exceptions) but can't
manage users, sources or subscribers: those stay with ``admin``. ``ALTER TYPE ... ADD
VALUE`` works inside a transaction from Postgres 12, provided the value isn't used in
the same transaction (it isn't).

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE auth.role ADD VALUE IF NOT EXISTS 'manager'")


def downgrade() -> None:
    # Postgres can't drop an enum value; users with the role would have to be moved first.
    pass
