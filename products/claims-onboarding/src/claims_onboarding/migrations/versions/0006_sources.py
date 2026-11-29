"""Watch folders (Spec 1 Phase 3b; ADR 0016): per-client SFTP / S3 sources with encrypted
credentials, and a ledger of every remote object pulled.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

S = "claims"


def upgrade() -> None:
    op.create_table(
        "file_sources",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=True),
        sa.Column("port", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(length=200), nullable=True),
        sa.Column("bucket", sa.String(length=63), nullable=True),
        sa.Column("endpoint_url", sa.String(length=500), nullable=True),
        sa.Column("region", sa.String(length=40), nullable=True),
        sa.Column("path", sa.String(length=500), nullable=False),
        sa.Column("file_pattern", sa.String(length=200), server_default="*", nullable=False),
        sa.Column("interval_minutes", sa.Integer(), server_default="15", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("host_key", sa.Text(), nullable=True),
        sa.Column("credentials_enc", sa.LargeBinary(), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=300), nullable=True),
        sa.Column("polling_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),  # fmt: skip
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),  # fmt: skip
        sa.CheckConstraint("kind IN ('sftp', 's3')", name="ck_file_sources_kind"),
        sa.CheckConstraint("interval_minutes >= 1", name="ck_file_sources_interval"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["claims.clients.tenant_id", "claims.clients.id"],
            name="fk_file_sources_client",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_file_sources_tenant_id"),
        schema=S,
    )
    op.create_index("ix_file_sources_client", "file_sources", ["tenant_id", "client_id"],
                    unique=False, schema=S)  # fmt: skip
    op.create_table(
        "source_objects",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("path", sa.String(length=800), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.String(length=100), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("outcome", sa.String(length=10), nullable=False),
        sa.Column("intake_id", sa.UUID(), nullable=True),
        sa.Column("moved_to", sa.String(length=900), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column(
            "seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),  # fmt: skip
        sa.CheckConstraint(
            "outcome IN ('accepted', 'rejected', 'duplicate')", name="ck_source_objects_outcome"
        ),  # fmt: skip
        sa.CheckConstraint(
            "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'", name="ck_source_objects_sha256"
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_id"],
            ["claims.file_sources.tenant_id", "claims.file_sources.id"],
            name="fk_source_objects_source",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "intake_id"],
            ["claims.intakes.tenant_id", "claims.intakes.id"],
            name="fk_source_objects_intake",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "source_id",
            "path",
            "size_bytes",
            "version",
            name="uq_source_objects_object",
        ),  # fmt: skip
        schema=S,
    )
    op.create_index("ix_source_objects_sha", "source_objects",
                    ["tenant_id", "source_id", "sha256"], unique=False, schema=S)  # fmt: skip


def downgrade() -> None:
    op.drop_index("ix_source_objects_sha", table_name="source_objects", schema=S)
    op.drop_table("source_objects", schema=S)
    op.drop_index("ix_file_sources_client", table_name="file_sources", schema=S)
    op.drop_table("file_sources", schema=S)
