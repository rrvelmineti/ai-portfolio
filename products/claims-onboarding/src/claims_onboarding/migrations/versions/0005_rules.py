"""Rules (Spec 1 Phase 6; ADR 0015): client formats, structured and approvable rule
definitions, and rule-result notes and as-of dates.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

S = "claims"


def upgrade() -> None:
    op.add_column("clients", sa.Column("date_format", sa.String(length=20), nullable=False,
                                       server_default="YYYY-MM-DD"), schema=S)  # fmt: skip
    op.add_column("clients", sa.Column("amount_style", sa.String(length=20), nullable=False,
                                       server_default="plain"), schema=S)  # fmt: skip
    for column in (
        (sa.Column("rule_type", sa.String(length=30), nullable=True)),
        (sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False,
                             server_default="{}")),
        (sa.Column("decided_by", sa.UUID(), nullable=True)),
        (sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True)),
        (sa.Column("rejected_reason", sa.Text(), nullable=True)),
        (sa.Column("model", sa.String(length=200), nullable=True)),
    ):  # fmt: skip
        op.add_column("rule_definitions", column, schema=S)
    op.drop_constraint("ck_rule_definitions_kind", "rule_definitions", schema=S)
    op.create_check_constraint("ck_rule_definitions_kind", "rule_definitions",
                               "kind IN ('built_in', 'analyst', 'ai')", schema=S)  # fmt: skip
    op.drop_constraint("ck_rule_definitions_status", "rule_definitions", schema=S)
    op.create_check_constraint(
        "ck_rule_definitions_status", "rule_definitions",
        "status IN ('draft', 'active', 'retired', 'rejected')", schema=S,
    )  # fmt: skip
    op.add_column("rule_results", sa.Column("note", sa.Text(), nullable=True), schema=S)
    op.add_column("rule_results", sa.Column("as_of", sa.Date(), nullable=True), schema=S)


def downgrade() -> None:
    op.drop_column("rule_results", "as_of", schema=S)
    op.drop_column("rule_results", "note", schema=S)
    op.drop_constraint("ck_rule_definitions_status", "rule_definitions", schema=S)
    op.create_check_constraint("ck_rule_definitions_status", "rule_definitions",
                               "status IN ('draft', 'active', 'retired')", schema=S)  # fmt: skip
    op.drop_constraint("ck_rule_definitions_kind", "rule_definitions", schema=S)
    op.create_check_constraint("ck_rule_definitions_kind", "rule_definitions",
                               "kind IN ('built_in', 'analyst')", schema=S)  # fmt: skip
    for name in ("model", "rejected_reason", "decided_at", "decided_by", "params", "rule_type"):
        op.drop_column("rule_definitions", name, schema=S)
    op.drop_column("clients", "amount_style", schema=S)
    op.drop_column("clients", "date_format", schema=S)
