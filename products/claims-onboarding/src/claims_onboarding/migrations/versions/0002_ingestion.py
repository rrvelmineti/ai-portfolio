"""Ingestion (Spec 1 Phase 3a; ADR 0011): upload attempts, encrypted parsed rows, storage
and hash columns on files, and per-client parse overrides.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intakes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("reasons", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("received_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_intakes_sha256"),
        sa.CheckConstraint("status IN ('accepted', 'rejected')", name="ck_intakes_status"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["claims.clients.tenant_id", "claims.clients.id"],
            name="fk_intakes_client",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_intakes_tenant_id"),
        schema="claims",
    )
    op.create_index(
        "ix_intakes_client_sha",
        "intakes",
        ["tenant_id", "client_id", "sha256"],
        unique=False,
        schema="claims",
    )
    op.create_table(
        "file_rows",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("masked", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("row_hash", sa.String(length=64), nullable=False),
        sa.Column("hash_key", sa.String(length=16), nullable=False),
        sa.Column("blank", sa.Boolean(), nullable=False),
        sa.Column("duplicate_of", sa.Integer(), nullable=True),
        sa.CheckConstraint("row_number >= 1 AND line >= 1", name="ck_file_rows_numbers"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["claims.files.tenant_id", "claims.files.id"],
            name="fk_file_rows_file",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "file_id", "row_number", name="uq_file_rows_row"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_file_rows_tenant_id"),
        schema="claims",
    )
    op.add_column(
        "clients",
        sa.Column(
            "parse_overrides",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        schema="claims",
    )
    op.add_column("files", sa.Column("intake_id", sa.UUID(), nullable=True), schema="claims")
    op.add_column(
        "files", sa.Column("storage_key", sa.String(length=100), nullable=True), schema="claims"
    )
    op.add_column(
        "files", sa.Column("wrapped_key", sa.LargeBinary(), nullable=True), schema="claims"
    )
    op.add_column(
        "files", sa.Column("rows_hash", sa.String(length=64), nullable=True), schema="claims"
    )
    op.add_column(
        "files", sa.Column("rows_hash_key", sa.String(length=16), nullable=True), schema="claims"
    )
    op.add_column(
        "files",
        sa.Column("raw_deleted_at", sa.DateTime(timezone=True), nullable=True),
        schema="claims",
    )
    op.create_index(
        "ix_files_client_rows_hash",
        "files",
        ["tenant_id", "client_id", "rows_hash"],
        unique=False,
        schema="claims",
    )
    op.create_check_constraint(
        "ck_files_storage",
        "files",
        "(storage_key IS NULL) = (wrapped_key IS NULL)",
        schema="claims",
    )
    op.create_foreign_key(
        "fk_files_intake",
        "files",
        "intakes",
        ["tenant_id", "intake_id"],
        ["tenant_id", "id"],
        source_schema="claims",
        referent_schema="claims",
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_files_intake", "files", schema="claims", type_="foreignkey")
    op.drop_constraint("ck_files_storage", "files", schema="claims", type_="check")
    op.drop_index("ix_files_client_rows_hash", table_name="files", schema="claims")
    op.drop_column("files", "raw_deleted_at", schema="claims")
    op.drop_column("files", "rows_hash_key", schema="claims")
    op.drop_column("files", "rows_hash", schema="claims")
    op.drop_column("files", "wrapped_key", schema="claims")
    op.drop_column("files", "storage_key", schema="claims")
    op.drop_column("files", "intake_id", schema="claims")
    op.drop_column("clients", "parse_overrides", schema="claims")
    op.drop_table("file_rows", schema="claims")
    op.drop_index("ix_intakes_client_sha", table_name="intakes", schema="claims")
    op.drop_table("intakes", schema="claims")
