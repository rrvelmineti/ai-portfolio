"""Recurring feeds (Spec 1 Phase 8; ADR 0020): mapping versions, recurring checks, file profiles,
and the ``accepted`` file status.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

S = "claims"
OLD_STATUSES = (
    "'received', 'masked', 'mapped', 'under_review', 'rules_run', 'issues_sent',"
    " 'ready_for_signoff', 'live'"
)
NEW_STATUSES = OLD_STATUSES + ", 'accepted'"


def _created_at(name: str = "created_at") -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"),
                     nullable=False)  # fmt: skip


def upgrade() -> None:
    op.drop_constraint("ck_files_status", "files", schema=S, type_="check")
    op.create_check_constraint("ck_files_status", "files", f"status IN ({NEW_STATUSES})", schema=S)
    op.create_table(
        "client_mapping_versions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("source_file_id", sa.UUID(), nullable=False),
        sa.Column("columns", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        _created_at(),
        sa.CheckConstraint("version >= 1", name="ck_client_mapping_versions_version"),
        sa.CheckConstraint(
            "kind IN ('onboarding', 'recurring')", name="ck_client_mapping_versions_kind"
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["claims.clients.tenant_id", "claims.clients.id"],
            name="fk_client_mapping_versions_client",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_file_id"],
            ["claims.files.tenant_id", "claims.files.id"],
            name="fk_client_mapping_versions_file",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_client_mapping_versions_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "client_id", "version", name="uq_client_mapping_versions_v"
        ),  # fmt: skip
        schema=S,
    )
    op.create_table(
        "recurring_checks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.UUID(), nullable=False),
        sa.Column("mapping_version_id", sa.UUID(), nullable=False),
        sa.Column("mapping_version", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("columns", sa.Integer(), nullable=False),
        sa.Column("carried", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("schema_diff", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("drift", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reasons", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decided_by", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        _created_at(),
        _created_at("updated_at"),
        sa.CheckConstraint(
            "outcome IN ('auto_accepted', 'accepted', 'exception', 'reonboarding')",
            name="ck_recurring_checks_outcome",
        ),
        sa.CheckConstraint(
            "(outcome IN ('auto_accepted', 'accepted'))"
            " = (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_recurring_checks_decided",
        ),
        sa.CheckConstraint(
            "columns >= 0 AND carried >= 0 AND changed >= 0", name="ck_recurring_checks_counts"
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["claims.files.tenant_id", "claims.files.id"],
            name="fk_recurring_checks_file",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["claims.clients.tenant_id", "claims.clients.id"],
            name="fk_recurring_checks_client",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "mapping_version_id"],
            ["claims.client_mapping_versions.tenant_id", "claims.client_mapping_versions.id"],
            name="fk_recurring_checks_version",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_recurring_checks_tenant_id"),
        sa.UniqueConstraint("tenant_id", "file_id", name="uq_recurring_checks_file"),
        schema=S,
    )
    op.create_index("ix_recurring_checks_outcome", "recurring_checks", ["tenant_id", "outcome"],
                    schema=S)  # fmt: skip
    op.create_table(
        "file_profiles",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.UUID(), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rules_run", sa.Integer(), nullable=False),
        sa.Column("failing_rules", sa.Integer(), nullable=False),
        _created_at(),
        sa.CheckConstraint(
            "rows >= 0 AND rules_run >= 0 AND failing_rules >= 0", name="ck_file_profiles_counts"
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["claims.files.tenant_id", "claims.files.id"],
            name="fk_file_profiles_file",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["claims.clients.tenant_id", "claims.clients.id"],
            name="fk_file_profiles_client",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_file_profiles_tenant_id"),
        sa.UniqueConstraint("tenant_id", "file_id", name="uq_file_profiles_file"),
        schema=S,
    )


def downgrade() -> None:
    op.drop_table("file_profiles", schema=S)
    op.drop_index("ix_recurring_checks_outcome", table_name="recurring_checks", schema=S)
    op.drop_table("recurring_checks", schema=S)
    op.drop_table("client_mapping_versions", schema=S)
    op.execute("DELETE FROM claims.files WHERE status = 'accepted'")
    op.drop_constraint("ck_files_status", "files", schema=S, type_="check")
    op.create_check_constraint("ck_files_status", "files", f"status IN ({OLD_STATUSES})", schema=S)
