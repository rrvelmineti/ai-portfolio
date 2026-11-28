"""AI column mapping (Spec 1 Phase 5; ADR 0013): mapping runs, approved-mapping examples
with pgvector embeddings, and the reason, sources and run of each suggestion.

``CREATE EXTENSION vector`` needs a role allowed to create it (a superuser, or a host that
allows it, such as Supabase or Neon). The extension stays on downgrade: other products may
use it.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-28
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from claims_onboarding.models import Vector
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _now() -> sa.Column[Any]:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                     nullable=False)  # fmt: skip


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "mapping_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("config", sa.String(length=200), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=True),
        sa.Column("cache_key", sa.String(length=64), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("latency_ms", sa.Numeric(precision=12, scale=1), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        _now(),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["claims.files.tenant_id", "claims.files.id"],
            name="fk_mapping_runs_file",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_mapping_runs_tenant_id"),
        schema="claims",
    )
    op.create_index("ix_mapping_runs_cache", "mapping_runs", ["tenant_id", "cache_key"],
                    schema="claims")  # fmt: skip
    op.add_column("mappings", sa.Column("reason", sa.Text(), nullable=True), schema="claims")
    op.add_column("mappings", sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()),
                                        nullable=True), schema="claims")  # fmt: skip
    op.add_column("mappings", sa.Column("run_id", sa.UUID(), nullable=True), schema="claims")
    op.create_foreign_key("fk_mappings_run", "mappings", "mapping_runs",
                          ["tenant_id", "run_id"], ["tenant_id", "id"], source_schema="claims",
                          referent_schema="claims", ondelete="RESTRICT")  # fmt: skip
    op.create_table(
        "mapping_examples",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.UUID(), nullable=False),
        sa.Column("mapping_id", sa.UUID(), nullable=False),
        sa.Column("target", sa.String(length=100), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedder", sa.String(length=100), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        _now(),
        sa.ForeignKeyConstraint(
            ["tenant_id", "mapping_id"],
            ["claims.mappings.tenant_id", "claims.mappings.id"],
            name="fk_mapping_examples_mapping",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["claims.clients.tenant_id", "claims.clients.id"],
            name="fk_mapping_examples_client",
            ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_mapping_examples_tenant_id"),
        sa.UniqueConstraint("tenant_id", "mapping_id", name="uq_mapping_examples_mapping"),
        schema="claims",
    )
    # cosine search per tenant; HNSW needs no training data and stays exact enough here
    op.execute("CREATE INDEX ix_mapping_examples_embedding ON claims.mapping_examples "
               "USING hnsw (embedding vector_cosine_ops)")  # fmt: skip


def downgrade() -> None:
    op.drop_table("mapping_examples", schema="claims")
    op.drop_constraint("fk_mappings_run", "mappings", schema="claims", type_="foreignkey")
    op.drop_column("mappings", "run_id", schema="claims")
    op.drop_column("mappings", "sources", schema="claims")
    op.drop_column("mappings", "reason", schema="claims")
    op.drop_index("ix_mapping_runs_cache", table_name="mapping_runs", schema="claims")
    op.drop_table("mapping_runs", schema="claims")
