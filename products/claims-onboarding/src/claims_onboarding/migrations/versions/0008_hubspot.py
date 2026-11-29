"""HubSpot sync (Spec 1 Phase 7b; ADR 0018): the outbox gets a ``hubspot`` destination.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

S = "claims"


def upgrade() -> None:
    op.drop_constraint("ck_outbox_destination", "outbox", schema=S, type_="check")
    op.create_check_constraint(
        "ck_outbox_destination", "outbox",
        "destination IN ('slack', 'github', 'signed', 'hubspot')", schema=S,
    )  # fmt: skip


def downgrade() -> None:
    op.execute("DELETE FROM claims.outbox WHERE destination = 'hubspot'")
    op.drop_constraint("ck_outbox_destination", "outbox", schema=S, type_="check")
    op.create_check_constraint(
        "ck_outbox_destination", "outbox",
        "destination IN ('slack', 'github', 'signed')", schema=S,
    )  # fmt: skip
