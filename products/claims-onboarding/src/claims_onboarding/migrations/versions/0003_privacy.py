"""Privacy (Spec 1 Phase 4; ADR 0012): privacy reports, per-client classification
corrections, and a database-enforced guard on deleting derived rows.

The guard: ``file_columns`` and ``file_rows`` rows may be deleted (by anyone but the table
owner) only when the transaction's ``claims.tenant_id`` setting names the row's tenant and
the parent file is at ``received``. The app sets the tenant with ``SET LOCAL`` in the
re-parse transaction; Postgres can't otherwise know it (every tenant shares the app role).
The owner (migrations, the nightly demo reset) is exempt.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


GUARD_FUNCTION = """
CREATE OR REPLACE FUNCTION claims.guard_derived_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    file_status text;
BEGIN
    IF current_user = (SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = TG_RELID) THEN
        RETURN OLD;  -- the owner: migrations and the nightly demo reset
    END IF;
    IF current_setting('claims.tenant_id', true) IS DISTINCT FROM OLD.tenant_id::text THEN
        RAISE EXCEPTION '% rows can only be deleted inside their own tenant', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT status INTO file_status FROM claims.files
        WHERE tenant_id = OLD.tenant_id AND id = OLD.file_id;
    IF file_status IS DISTINCT FROM 'received' THEN
        RAISE EXCEPTION '% rows can only be deleted while their file is at received (it is %)',
            TG_TABLE_NAME, coalesce(file_status, 'missing')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN OLD;
END;
$$;
"""


def upgrade() -> None:
    op.create_table(
        "privacy_reports",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["claims.files.tenant_id", "claims.files.id"],
            name="fk_privacy_reports_file",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "file_id", name="uq_privacy_reports_file"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_privacy_reports_tenant_id"),
        schema="claims",
    )
    op.execute(GUARD_FUNCTION)
    for table in ("file_columns", "file_rows"):
        op.execute(
            f"CREATE TRIGGER {table}_guard_delete BEFORE DELETE ON claims.{table} "
            "FOR EACH ROW EXECUTE FUNCTION claims.guard_derived_delete()"
        )
    op.add_column(
        "clients",
        sa.Column(
            "pii_overrides",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        schema="claims",
    )


def downgrade() -> None:
    for table in ("file_columns", "file_rows"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_guard_delete ON claims.{table}")
    op.execute("DROP FUNCTION IF EXISTS claims.guard_derived_delete()")
    op.drop_column("clients", "pii_overrides", schema="claims")
    op.drop_table("privacy_reports", schema="claims")
