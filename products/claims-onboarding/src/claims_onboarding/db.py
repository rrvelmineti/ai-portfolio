"""Database wiring for claims onboarding (schema ``claims``)."""

from __future__ import annotations

from pathlib import Path

from ai_platform_common.db import downgrade_migrations, run_migrations
from sqlalchemy import URL

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
VERSION_TABLE = "alembic_version_claims"


def migrate(url: str | URL, revision: str = "head") -> None:
    """Apply the claims migrations (owner role)."""
    run_migrations(MIGRATIONS_DIR, url, version_table=VERSION_TABLE, revision=revision)


def downgrade(url: str | URL, revision: str = "base") -> None:
    """Revert the claims migrations (tests and local use)."""
    downgrade_migrations(MIGRATIONS_DIR, url, version_table=VERSION_TABLE, revision=revision)


# The app role's privileges on this schema (passed to the demo role bootstrap by
# scripts/migrate_and_bootstrap.py). From what the service does: no DELETE anywhere;
# SELECT ... FOR UPDATE needs UPDATE; sign-offs are insert-only. File columns and rows are
# derived from the raw file and are replaced when a ``received`` file is re-parsed with
# overrides, so they (only) can be deleted.
CLAIMS_GRANTS: dict[str, tuple[str, ...]] = {
    "claims.clients": ("SELECT", "INSERT", "UPDATE"),
    "claims.data_dictionaries": ("SELECT", "INSERT", "UPDATE"),
    "claims.files": ("SELECT", "INSERT", "UPDATE"),
    "claims.file_columns": ("SELECT", "INSERT", "DELETE"),
    # rows: re-masking updates only the masked copy (a column-level grant), never the
    # ciphertext; deletes also need the DB guard (file at received, own tenant).
    "claims.file_rows": ("SELECT", "INSERT", "DELETE", "UPDATE (masked)"),
    "claims.privacy_reports": ("SELECT", "INSERT", "UPDATE"),
    "claims.intakes": ("SELECT", "INSERT", "UPDATE"),
    "claims.mappings": ("SELECT", "INSERT", "UPDATE"),
    "claims.mapping_runs": ("SELECT", "INSERT"),
    # approved-mapping examples: removed when an approval is withdrawn
    "claims.mapping_examples": ("SELECT", "INSERT", "DELETE"),
    "claims.rule_definitions": ("SELECT", "INSERT", "UPDATE"),
    "claims.rule_results": ("SELECT", "INSERT", "UPDATE"),
    # issue letters (Phase 7a): drafts are edited, approved letters are frozen by the service;
    # revisions, comparisons and outbox rows are written once (an outbox row is updated as it
    # is delivered)
    "claims.issue_letters": ("SELECT", "INSERT", "UPDATE"),
    "claims.issue_letter_revisions": ("SELECT", "INSERT"),
    "claims.file_comparisons": ("SELECT", "INSERT", "UPDATE"),
    "claims.webhook_subscriptions": ("SELECT", "INSERT", "UPDATE"),
    "claims.outbox": ("SELECT", "INSERT", "UPDATE"),
    "claims.go_live_signoffs": ("SELECT", "INSERT"),
    # watch folders (ADR 0016): sources are edited (and claimed while polling); the ledger
    # is append-plus-update (an object's outcome and where it was moved), never deleted
    "claims.file_sources": ("SELECT", "INSERT", "UPDATE"),
    "claims.source_objects": ("SELECT", "INSERT", "UPDATE"),
    # recurring feeds (Phase 8): versions are written once; a check is updated as the file
    # moves on (reasons, then accepted); a profile is written, and refreshed if rules re-run
    "claims.client_mapping_versions": ("SELECT", "INSERT"),
    "claims.recurring_checks": ("SELECT", "INSERT", "UPDATE"),
    "claims.file_profiles": ("SELECT", "INSERT", "UPDATE"),
}
