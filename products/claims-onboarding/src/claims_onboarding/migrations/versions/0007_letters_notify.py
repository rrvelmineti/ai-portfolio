"""Issue letters, resubmission comparison and notifications (Spec 1 Phase 7a; ADR 0017):
reworks the unused ``issue_letters`` table, adds letter revisions, file comparisons, webhook
subscriptions and the delivery outbox.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

S = "claims"
NOW = sa.text("now()")


def _fk(name: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{S}.{target}.tenant_id", f"{S}.{target}.id"],
        name=name,
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    # ---- issue_letters: unused until now, so reshaped in place
    op.drop_constraint("ck_issue_letters_sent", "issue_letters", schema=S)
    op.drop_constraint("ck_issue_letters_status", "issue_letters", schema=S)
    op.alter_column("issue_letters", "sent_by", new_column_name="approved_by", schema=S)
    op.alter_column("issue_letters", "sent_at", new_column_name="approved_at", schema=S)
    op.add_column("issue_letters", sa.Column("source", sa.String(20), server_default="rules",
                                             nullable=False), schema=S)  # fmt: skip
    op.add_column("issue_letters", sa.Column("signoff_id", sa.UUID(), nullable=True), schema=S)
    op.add_column(
        "issue_letters",
        sa.Column("template_version", sa.String(20), server_default="1", nullable=False),
        schema=S,
    )
    op.add_column("issue_letters", sa.Column("revision", sa.Integer(), server_default="1",
                                             nullable=False), schema=S)  # fmt: skip
    op.add_column(
        "issue_letters",
        sa.Column(
            "content", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        schema=S,
    )
    op.add_column("issue_letters", sa.Column("html", sa.Text(), nullable=True), schema=S)
    op.add_column("issue_letters", sa.Column("pdf", sa.LargeBinary(), nullable=True), schema=S)
    op.add_column(
        "issue_letters",
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        schema=S,
    )
    for column in ("source", "template_version", "revision", "content"):
        op.alter_column("issue_letters", column, server_default=None, schema=S)
    op.create_check_constraint(
        "ck_issue_letters_status", "issue_letters", "status IN ('draft', 'approved')", schema=S
    )
    op.create_check_constraint(
        "ck_issue_letters_source", "issue_letters",
        "source IN ('rules', 'signoff_rejection')", schema=S,
    )  # fmt: skip
    op.create_check_constraint("ck_issue_letters_revision", "issue_letters", "revision >= 1",
                               schema=S)  # fmt: skip
    op.create_check_constraint(
        "ck_issue_letters_approved", "issue_letters",
        "(status = 'approved') = (approved_by IS NOT NULL AND approved_at IS NOT NULL"
        " AND html IS NOT NULL AND pdf IS NOT NULL)", schema=S,
    )  # fmt: skip
    op.create_unique_constraint("uq_issue_letters_file", "issue_letters",
                                ["tenant_id", "file_id"], schema=S)  # fmt: skip
    op.create_foreign_key(
        "fk_issue_letters_signoff", "issue_letters", "go_live_signoffs",
        ["tenant_id", "signoff_id"], ["tenant_id", "id"],
        source_schema=S, referent_schema=S, ondelete="RESTRICT",
    )  # fmt: skip

    op.create_table(
        "issue_letter_revisions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("letter_id", sa.UUID(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("edited_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        _fk("fk_letter_revisions_letter", "letter_id", "issue_letters"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "letter_id", "revision", name="uq_letter_revisions"),
        schema=S,
    )

    op.create_table(
        "file_comparisons",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("previous_file_id", sa.UUID(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        _fk("fk_file_comparisons_file", "file_id", "files"),
        _fk("fk_file_comparisons_previous", "previous_file_id", "files"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "file_id", name="uq_file_comparisons_file"),
        schema=S,
    )

    op.create_table(
        "webhook_subscriptions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("credentials_enc", sa.LargeBinary(), nullable=False),
        sa.Column("events", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_webhook_subscriptions_tenant_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_webhook_subscriptions_name"),
        schema=S,
    )

    op.create_table(
        "outbox",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("destination", sa.String(10), nullable=False),
        sa.Column("subscription_id", sa.UUID(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "next_attempt_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False
        ),  # fmt: skip
        sa.Column("last_error", sa.String(40), nullable=True),
        sa.Column("last_status", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'sent', 'dead')", name="ck_outbox_status"),
        sa.CheckConstraint(
            "destination IN ('slack', 'github', 'signed')", name="ck_outbox_destination"
        ),  # fmt: skip
        _fk("fk_outbox_subscription", "subscription_id", "webhook_subscriptions"),
        sa.PrimaryKeyConstraint("id"),
        schema=S,
    )
    op.create_index("ix_outbox_due", "outbox", ["status", "next_attempt_at"], schema=S)


def downgrade() -> None:
    op.drop_index("ix_outbox_due", table_name="outbox", schema=S)
    op.drop_table("outbox", schema=S)
    op.drop_table("webhook_subscriptions", schema=S)
    op.drop_table("file_comparisons", schema=S)
    op.drop_table("issue_letter_revisions", schema=S)
    op.drop_constraint("fk_issue_letters_signoff", "issue_letters", schema=S, type_="foreignkey")
    op.drop_constraint("uq_issue_letters_file", "issue_letters", schema=S, type_="unique")
    for name in ("ck_issue_letters_approved", "ck_issue_letters_revision",
                 "ck_issue_letters_source", "ck_issue_letters_status"):  # fmt: skip
        op.drop_constraint(name, "issue_letters", schema=S, type_="check")
    for column in ("updated_at", "pdf", "html", "content", "revision", "template_version",
                   "signoff_id", "source"):  # fmt: skip
        op.drop_column("issue_letters", column, schema=S)
    op.alter_column("issue_letters", "approved_at", new_column_name="sent_at", schema=S)
    op.alter_column("issue_letters", "approved_by", new_column_name="sent_by", schema=S)
    op.create_check_constraint("ck_issue_letters_status", "issue_letters",
                               "status IN ('draft', 'sent')", schema=S)  # fmt: skip
    op.create_check_constraint(
        "ck_issue_letters_sent", "issue_letters",
        "(status = 'sent') = (sent_by IS NOT NULL AND sent_at IS NOT NULL)", schema=S,
    )  # fmt: skip
