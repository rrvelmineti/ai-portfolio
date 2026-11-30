"""The claims onboarding data model (schema ``claims``; ADR 0009).

Every table has ``tenant_id``. A *tenant* is the onboarding organisation using the
platform; a *client* is a health plan being onboarded inside that tenant.

Tenant isolation is enforced twice:

1. in code: every query goes through a ``TenantScope`` taken from the access token
   (``service.py``), so a tenant id never comes from a request body;
2. in the database: every parent has ``UNIQUE (tenant_id, id)`` and every child
   references it with a composite ``(tenant_id, parent_id)`` foreign key, so a row can
   never point at another tenant's row, even through a bug.

Statuses are strings with CHECK constraints (not Postgres enums), so later phases can
add values with a plain constraint change.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

SCHEMA = "claims"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


# ---------------------------------------------------------------- statuses


class ClientStatus(StrEnum):
    ONBOARDING = "onboarding"
    LIVE = "live"
    ON_HOLD = "on_hold"


class FileStatus(StrEnum):
    """A file's lifecycle; ``status.py`` holds the allowed transitions."""

    RECEIVED = "received"
    MASKED = "masked"
    MAPPED = "mapped"
    UNDER_REVIEW = "under_review"
    RULES_RUN = "rules_run"
    ISSUES_SENT = "issues_sent"
    READY_FOR_SIGNOFF = "ready_for_signoff"
    LIVE = "live"
    ACCEPTED = (
        "accepted"  # a recurring file passed every check, or a manager cleared its exceptions
    )


class DictionaryStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    SUPERSEDED = "superseded"


class MappingStatus(StrEnum):
    SUGGESTED = "suggested"
    APPROVED = "approved"
    REJECTED = "rejected"


class RuleKind(StrEnum):
    BUILT_IN = "built_in"
    ANALYST = "analyst"
    AI = "ai"  # suggested by a model, accepted by an analyst (Phase 6)


class RuleStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"
    REJECTED = "rejected"  # a draft the second person turned down (Phase 6)


class Severity(StrEnum):
    BLOCKER = "blocker"
    WARNING = "warning"


class LetterStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"  # a manager approved it; the file moved to issues_sent


class LetterSource(StrEnum):
    RULES = "rules"  # drafted from the rule results of a file at rules_run
    SIGNOFF_REJECTION = "signoff_rejection"  # drafted from a rejected go-live sign-off


class OutboxStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    DEAD = "dead"  # gave up after the maximum number of attempts


class Destination(StrEnum):
    SLACK = "slack"
    GITHUB = "github"
    SIGNED = "signed"  # a subscriber's URL, with an HMAC signature
    HUBSPOT = "hubspot"  # "sync this client to HubSpot" (Phase 7b; ADR 0018)


class SignoffDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class VersionKind(StrEnum):
    ONBOARDING = "onboarding"  # the mappings of the file that went live
    RECURRING = "recurring"  # the mappings after a recurring file's changes were accepted


class RecurringOutcome(StrEnum):
    AUTO_ACCEPTED = "auto_accepted"  # the system accepted it: every check passed
    ACCEPTED = "accepted"  # a manager accepted it after reviewing the exceptions
    EXCEPTION = "exception"  # a person has to look (the reasons say why)
    REONBOARDING = "reonboarding"  # too many columns changed: full review, nothing carried


class IntakeStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


def _in(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


# ---------------------------------------------------------------- helpers


class Vector(UserDefinedType[list[float]]):
    """pgvector's ``vector(n)`` without the ``pgvector`` package: text in, text out."""

    cache_ok = True

    def __init__(self, dim: int | str = 384) -> None:
        self.dim = int(dim)

    def get_col_spec(self, **_kw: Any) -> str:  # noqa: ANN401 - SQLAlchemy's signature
        return f"vector({self.dim})"

    def bind_processor(self, dialect: Any) -> Any:  # noqa: ANN401, ARG002
        def process(value: list[float] | None) -> str | None:
            return None if value is None else "[" + ",".join(f"{x:.7g}" for x in value) + "]"

        return process

    def result_processor(self, dialect: Any, coltype: Any) -> Any:  # noqa: ANN401, ARG002
        def process(value: str | None) -> list[float] | None:
            return None if value is None else [float(x) for x in value.strip("[]").split(",")]

        return process


ischema_names["vector"] = Vector  # reflection (and Alembic's comparison) know the type


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _tenant() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), nullable=False)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _fk(name: str, column: str, target: str, *, via: str | None = None) -> ForeignKeyConstraint:
    """``(tenant_id, [via,] column) -> target(tenant_id, [via,] id)``.

    No reference can cross tenants; with ``via`` it can't cross that parent either
    (e.g. a mapping's column must belong to the mapping's own file).
    """
    local = ["tenant_id", *([via] if via else []), column]
    remote = [f"{SCHEMA}.{target}.{c}" for c in ("tenant_id", *([via] if via else []), "id")]
    return ForeignKeyConstraint(local, remote, name=name, ondelete="RESTRICT")


# ---------------------------------------------------------------- tables


class Client(Base):
    """A health plan being onboarded."""

    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_clients_tenant_id"),
        UniqueConstraint("tenant_id", "code", name="uq_clients_tenant_code"),
        CheckConstraint(_in("status", ClientStatus), name="ck_clients_status"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=ClientStatus.ONBOARDING)
    go_live_target: Mapped[date | None] = mapped_column(Date)
    # parse settings the analyst chose for this client's files (encoding, delimiter, ...)
    parse_overrides: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict,
                                                           server_default="{}")  # fmt: skip
    # an analyst's corrections to column PII classification: header -> type
    # Phase 6: the client's formats, used by rules (date rules, numbers)
    date_format: Mapped[str] = mapped_column(String(20), nullable=False, default="YYYY-MM-DD",
                                             server_default="YYYY-MM-DD")  # fmt: skip
    amount_style: Mapped[str] = mapped_column(String(20), nullable=False, default="plain",
                                              server_default="plain")  # fmt: skip
    pii_overrides: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict,
                                                         server_default="{}")  # fmt: skip
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


class Intake(Base):
    """One upload attempt, accepted or rejected. A rejected file never becomes a ``files``
    row, so it never enters the status machine; its raw bytes are never stored."""

    __tablename__ = "intakes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_intakes_tenant_id"),
        CheckConstraint(_in("status", IntakeStatus), name="ck_intakes_status"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_intakes_sha256"),
        _fk("fk_intakes_client", "client_id", "clients"),
        Index("ix_intakes_client_sha", "tenant_id", "client_id", "sha256"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # upload | sftp | s3
    filename: Mapped[str] = mapped_column(String(255), nullable=False)  # cleaned, display only
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str | None] = mapped_column(String(10))  # text | xlsx (sniffed)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    received_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


class DataDictionary(Base):
    """Target fields for a client (or the tenant default when ``client_id`` is null)."""

    __tablename__ = "data_dictionaries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_data_dictionaries_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "client_id",
            "version",
            name="uq_data_dictionaries_version",
            postgresql_nulls_not_distinct=True,
        ),  # fmt: skip
        CheckConstraint(_in("status", DictionaryStatus), name="ck_data_dictionaries_status"),
        CheckConstraint("version >= 1", name="ck_data_dictionaries_version"),
        _fk("fk_data_dictionaries_client", "client_id", "clients"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=DictionaryStatus.DRAFT)
    # [{"name": "claim_id", "description": "...", "required": true}, ...]
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


class ClaimsFile(Base):
    """One file a client sent. Metadata only in Phase 1 (no contents are stored)."""

    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_files_tenant_id"),
        UniqueConstraint("tenant_id", "client_id", "id", name="uq_files_tenant_client_id"),
        UniqueConstraint("tenant_id", "client_id", "sequence", name="uq_files_sequence"),
        CheckConstraint(_in("status", FileStatus), name="ck_files_status"),
        CheckConstraint("sequence >= 1", name="ck_files_sequence"),
        CheckConstraint("size_bytes >= 0", name="ck_files_size"),
        CheckConstraint("row_count IS NULL OR row_count >= 0", name="ck_files_row_count"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_files_sha256"),
        CheckConstraint(
            "previous_file_id IS NULL OR previous_file_id <> id", name="ck_files_previous_not_self"
        ),  # fmt: skip
        _fk("fk_files_client", "client_id", "clients"),
        # a resubmission follows a file of the same client
        _fk("fk_files_previous", "previous_file_id", "files", via="client_id"),
        _fk("fk_files_dictionary", "dictionary_id", "data_dictionaries"),
        _fk("fk_files_intake", "intake_id", "intakes"),
        CheckConstraint("(storage_key IS NULL) = (wrapped_key IS NULL)", name="ck_files_storage"),
        Index("ix_files_tenant_status", "tenant_id", "status"),
        Index("ix_files_client_rows_hash", "tenant_id", "client_id", "rows_hash"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    dictionary_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    row_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=FileStatus.RECEIVED)
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Ingestion (Phase 3a). Null for metadata-only files (the demo seed).
    intake_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    storage_key: Mapped[str | None] = mapped_column(String(100))  # object key of the ciphertext
    wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary)  # data key, wrapped by the KEK
    rows_hash: Mapped[str | None] = mapped_column(String(64))  # HMAC (per tenant) of all rows
    rows_hash_key: Mapped[str | None] = mapped_column(String(16))  # which hash key made it
    raw_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class FileRow(Base):
    """One parsed row. ``data`` is the row encrypted with the file's data key; ``masked``
    is its masked copy (Phase 4, ADR 0012), the only form a model may see. Hashes are
    per-tenant HMACs, never plain SHA-256."""

    __tablename__ = "file_rows"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_rows_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", "row_number", name="uq_file_rows_row"),
        CheckConstraint("row_number >= 1 AND line >= 1", name="ck_file_rows_numbers"),
        _fk("fk_file_rows_file", "file_id", "files"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)  # 1 = first record
    line: Mapped[int] = mapped_column(Integer, nullable=False)  # physical line / sheet row
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    masked: Mapped[list[str] | None] = mapped_column(JSONB)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash_key: Mapped[str] = mapped_column(String(16), nullable=False)
    blank: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    duplicate_of: Mapped[int | None] = mapped_column(Integer)  # earlier identical row_number


class PrivacyReport(Base):
    """A file's privacy report: column types and masked counts, never values (ADR 0012).
    A file can move from ``received`` to ``masked`` only once it has one."""

    __tablename__ = "privacy_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_privacy_reports_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", name="uq_privacy_reports_file"),
        _fk("fk_privacy_reports_file", "file_id", "files"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FileColumn(Base):
    """A column heading as the client wrote it."""

    __tablename__ = "file_columns"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_columns_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", "id", name="uq_file_columns_tenant_file_id"),
        UniqueConstraint("tenant_id", "file_id", "position", name="uq_file_columns_position"),
        CheckConstraint("position >= 0", name="ck_file_columns_position"),
        _fk("fk_file_columns_file", "file_id", "files"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    header: Mapped[str] = mapped_column(String(300), nullable=False)


class ColumnMapping(Base):
    """A suggestion that a file column holds a target field, and the analyst's decision."""

    __tablename__ = "mappings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_mappings_tenant_id"),
        UniqueConstraint(
            "tenant_id", "file_column_id", "target_field", name="uq_mappings_column_field"
        ),  # fmt: skip
        CheckConstraint(_in("status", MappingStatus), name="ck_mappings_status"),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_mappings_confidence",
        ),  # fmt: skip
        # who decided is recorded, and only for the decision that was made
        CheckConstraint(
            "(status = 'suggested' AND approved_by IS NULL AND rejected_by IS NULL"
            " AND decided_at IS NULL)"
            " OR (status = 'approved' AND approved_by IS NOT NULL AND rejected_by IS NULL"
            " AND decided_at IS NOT NULL)"
            " OR (status = 'rejected' AND rejected_by IS NOT NULL AND approved_by IS NULL"
            " AND decided_at IS NOT NULL)",
            name="ck_mappings_decision",
        ),
        _fk("fk_mappings_file", "file_id", "files"),
        # the column must belong to this mapping's file
        _fk("fk_mappings_file_column", "file_column_id", "file_columns", via="file_id"),
        _fk("fk_mappings_run", "run_id", "mapping_runs"),
        Index("ix_mappings_file_status", "tenant_id", "file_id", "status"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_column_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_field: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=MappingStatus.SUGGESTED)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    model: Mapped[str | None] = mapped_column(String(200))  # null = suggested by a person
    suggested_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    rejected_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    # Phase 5: why it was suggested (no values) and each signal's say, from which run
    reason: Mapped[str | None] = mapped_column(Text)
    sources: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class MappingRun(Base):
    """One run of the mapping pipeline on a file (ADR 0013): the configuration, every
    column's outcome (suggested, abstained, ambiguous or withheld, with candidates and
    reasons; never values), and the model call's tokens, cost, latency and cache key."""

    __tablename__ = "mapping_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_mapping_runs_tenant_id"),
        _fk("fk_mapping_runs_file", "file_id", "files"),
        Index("ix_mapping_runs_cache", "tenant_id", "cache_key"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    config: Mapped[str] = mapped_column(String(200), nullable=False)
    model: Mapped[str | None] = mapped_column(String(200))
    cache_key: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[Decimal | None] = mapped_column(Numeric(12, 1))
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


class MappingExample(Base):
    """An approved mapping as a retrieval example: the column's readable header and sample
    shape (no values) -> target, with its e5 embedding. Tenant-scoped; removed if the
    approval is withdrawn."""

    __tablename__ = "mapping_examples"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_mapping_examples_tenant_id"),
        UniqueConstraint("tenant_id", "mapping_id", name="uq_mapping_examples_mapping"),
        _fk("fk_mapping_examples_mapping", "mapping_id", "mappings"),
        _fk("fk_mapping_examples_client", "client_id", "clients"),
        Index(
            "ix_mapping_examples_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),  # fmt: skip
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    mapping_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target: Mapped[str] = mapped_column(String(100), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedder: Mapped[str] = mapped_column(String(100), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(384), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class RuleDefinition(Base):
    """A versioned check on one target field. ``client_id`` null = tenant-wide."""

    __tablename__ = "rule_definitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_rule_definitions_tenant_id"),
        UniqueConstraint("tenant_id", "rule_key", "version", name="uq_rule_definitions_version"),
        CheckConstraint(_in("kind", RuleKind), name="ck_rule_definitions_kind"),
        CheckConstraint(_in("status", RuleStatus), name="ck_rule_definitions_status"),
        CheckConstraint(_in("severity", Severity), name="ck_rule_definitions_severity"),
        CheckConstraint("version >= 1", name="ck_rule_definitions_version"),
        _fk("fk_rule_definitions_client", "client_id", "clients"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    rule_key: Mapped[str] = mapped_column(String(100), nullable=False)  # stable across versions
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    target_field: Mapped[str] = mapped_column(String(100), nullable=False)
    rule_text: Mapped[str] = mapped_column(Text, nullable=False)  # e.g. "exactly 10 digits"
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=RuleStatus.DRAFT)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()
    # Phase 6: the structured rule the engine runs, and the four-eyes decision
    rule_type: Mapped[str | None] = mapped_column(String(30))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict,
                                                   server_default="{}")  # fmt: skip
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(200))  # for kind "ai"


class RuleResult(Base):
    """How many rows of a file failed one rule (examples are stored masked)."""

    __tablename__ = "rule_results"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_rule_results_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", "rule_definition_id", name="uq_rule_results_rule"),
        CheckConstraint(_in("severity", Severity), name="ck_rule_results_severity"),
        CheckConstraint("failed_rows >= 0", name="ck_rule_results_failed_rows"),
        _fk("fk_rule_results_file", "file_id", "files"),
        _fk("fk_rule_results_rule", "rule_definition_id", "rule_definitions"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    rule_definition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)  # copied from the rule
    failed_rows: Mapped[int] = mapped_column(Integer, nullable=False)
    examples: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = _created_at()
    note: Mapped[str | None] = mapped_column(Text)  # e.g. "required field not mapped"
    as_of: Mapped[date | None] = mapped_column(Date)  # date-relative rules' reference date


class IssueLetter(Base):
    """The letter to the client listing what to fix in a file (Phase 7a; ADR 0017).

    One per file. ``content`` is structured (system facts plus the few texts an analyst may
    edit); ``body`` is its plain-text form. Approval, by a manager who edited no revision,
    freezes ``html`` and ``pdf`` and moves the file to ``issues_sent``. Nothing in a letter is
    a claim value: headings, rule texts, counts and row numbers only.
    """

    __tablename__ = "issue_letters"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_issue_letters_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", name="uq_issue_letters_file"),
        CheckConstraint(_in("status", LetterStatus), name="ck_issue_letters_status"),
        CheckConstraint(_in("source", LetterSource), name="ck_issue_letters_source"),
        CheckConstraint("revision >= 1", name="ck_issue_letters_revision"),
        CheckConstraint(
            "(status = 'approved') = (approved_by IS NOT NULL AND approved_at IS NOT NULL"
            " AND html IS NOT NULL AND pdf IS NOT NULL)",
            name="ck_issue_letters_approved",
        ),  # fmt: skip
        _fk("fk_issue_letters_file", "file_id", "files"),
        _fk("fk_issue_letters_signoff", "signoff_id", "go_live_signoffs"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=LetterStatus.DRAFT)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default=LetterSource.RULES)
    signoff_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    template_version: Mapped[str] = mapped_column(String(20), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)  # plain text of ``content``
    html: Mapped[str | None] = mapped_column(Text)  # frozen at approval
    pdf: Mapped[bytes | None] = mapped_column(LargeBinary)  # frozen at approval
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class IssueLetterRevision(Base):
    """Every version of a letter's wording and who wrote it (``edited_by`` is null for the
    system's own draft). Whoever appears here can't approve the letter."""

    __tablename__ = "issue_letter_revisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "letter_id", "revision", name="uq_letter_revisions"),
        _fk("fk_letter_revisions_letter", "letter_id", "issue_letters"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    letter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    edited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


class FileComparison(Base):
    """A resubmitted file compared with the one it replaces (Phase 7a): which rules'
    problems were fixed, are still open, or are new, and what changed in rows and columns.
    Counts and headings only."""

    __tablename__ = "file_comparisons"
    __table_args__ = (
        UniqueConstraint("tenant_id", "file_id", name="uq_file_comparisons_file"),
        _fk("fk_file_comparisons_file", "file_id", "files"),
        _fk("fk_file_comparisons_previous", "previous_file_id", "files"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    previous_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class WebhookSubscription(Base):
    """A subscriber to signed outbound webhooks. The URL and the shared secret are sealed
    in ``credentials_enc`` (they may be secrets themselves); only the host is kept in clear
    for display."""

    __tablename__ = "webhook_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_webhook_subscriptions_tenant_id"),
        UniqueConstraint("tenant_id", "name", name="uq_webhook_subscriptions_name"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    credentials_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    events: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OutboxEvent(Base):
    """One event to deliver to one destination. Written in the same transaction as the
    change it reports, delivered after commit, retried with backoff, and resent on startup
    (or by the ``retry`` command) while it is still pending. The payload is counts and
    links only."""

    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint(_in("status", OutboxStatus), name="ck_outbox_status"),
        CheckConstraint(_in("destination", Destination), name="ck_outbox_destination"),
        _fk("fk_outbox_subscription", "subscription_id", "webhook_subscriptions"),
        Index("ix_outbox_due", "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    destination: Mapped[str] = mapped_column(String(10), nullable=False)
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default=OutboxStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(String(40))  # a short code, never a URL
    last_status: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GoLiveSignoff(Base):
    """A manager's go-live decision on a file (four-eyes: never the mapping approver).

    Approved: the file goes live. Rejected: with a reason, back to ``under_review``
    (internal fix) or to ``issues_sent`` (the client must resubmit).
    """

    __tablename__ = "go_live_signoffs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_go_live_signoffs_tenant_id"),
        CheckConstraint(_in("decision", SignoffDecision), name="ck_go_live_signoffs_decision"),
        # approval: no return target; rejection: a reason and where the file went back to
        CheckConstraint(
            "(decision = 'approved' AND returned_to IS NULL)"
            " OR (decision = 'rejected' AND returned_to IS NOT NULL"
            " AND returned_to IN ('under_review', 'issues_sent')"
            " AND length(btrim(reason)) > 0)",
            name="ck_go_live_signoffs_outcome",
        ),
        _fk("fk_go_live_signoffs_file", "file_id", "files"),
        # at most one approval per file
        Index(
            "uq_go_live_signoffs_one_approval",
            "tenant_id",
            "file_id",
            unique=True,
            postgresql_where="decision = 'approved'",
        ),  # fmt: skip
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    signed_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")  # required to reject
    returned_to: Mapped[str | None] = mapped_column(String(20))  # rejected: where the file went
    signed_at: Mapped[datetime] = _created_at()


class ClientMappingVersion(Base):
    """The approved mapping of a client's feed at one point in time (Phase 8; ADR 0020).

    v1 is written when the client's first file goes live; a later version when a manager
    accepts a recurring file whose mappings changed. ``columns`` holds, per mapped target
    field, the heading, its position and the *shape* of its masked samples ("9-9-9" for a
    date written 2026-05-17): structure only, never a value."""

    __tablename__ = "client_mapping_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_client_mapping_versions_tenant_id"),
        UniqueConstraint("tenant_id", "client_id", "version", name="uq_client_mapping_versions_v"),
        CheckConstraint("version >= 1", name="ck_client_mapping_versions_version"),
        CheckConstraint(_in("kind", VersionKind), name="ck_client_mapping_versions_kind"),
        _fk("fk_client_mapping_versions_client", "client_id", "clients"),
        _fk("fk_client_mapping_versions_file", "source_file_id", "files"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    source_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    columns: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


class RecurringCheck(Base):
    """What the checks found on one recurring file, and who accepted it (Phase 8).

    Counts, rates, field names and column headings only: no value from a row. ``reasons`` is
    the exception list a person sees; it is empty exactly when the file was auto-accepted."""

    __tablename__ = "recurring_checks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_recurring_checks_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", name="uq_recurring_checks_file"),
        CheckConstraint(_in("outcome", RecurringOutcome), name="ck_recurring_checks_outcome"),
        # an accepted file records who accepted it and when (the system user for an auto-accept)
        CheckConstraint(
            "(outcome IN ('auto_accepted', 'accepted'))"
            " = (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_recurring_checks_decided",
        ),
        CheckConstraint(
            "columns >= 0 AND carried >= 0 AND changed >= 0", name="ck_recurring_checks_counts"
        ),  # fmt: skip
        _fk("fk_recurring_checks_file", "file_id", "files"),
        _fk("fk_recurring_checks_client", "client_id", "clients"),
        _fk("fk_recurring_checks_version", "mapping_version_id", "client_mapping_versions"),
        Index("ix_recurring_checks_outcome", "tenant_id", "outcome"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    mapping_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    mapping_version: Mapped[int] = mapped_column(Integer, nullable=False)  # for display
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    columns: Mapped[int] = mapped_column(Integer, nullable=False)  # columns in the file
    carried: Mapped[int] = mapped_column(Integer, nullable=False)  # mappings carried, no model
    changed: Mapped[int] = mapped_column(Integer, nullable=False)  # columns needing a person
    schema_diff: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    drift: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)  # a manager's note when accepting
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FileProfile(Base):
    """Counts that describe one file, the baseline later recurring files are compared with:
    rows, and per mapped field the blank share and distinct count; how many rules failed.
    Never a value (Phase 8)."""

    __tablename__ = "file_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_profiles_tenant_id"),
        UniqueConstraint("tenant_id", "file_id", name="uq_file_profiles_file"),
        CheckConstraint(
            "rows >= 0 AND rules_run >= 0 AND failing_rules >= 0", name="ck_file_profiles_counts"
        ),  # fmt: skip
        _fk("fk_file_profiles_file", "file_id", "files"),
        _fk("fk_file_profiles_client", "client_id", "clients"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    rows: Mapped[int] = mapped_column(Integer, nullable=False)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    rules_run: Mapped[int] = mapped_column(Integer, nullable=False)
    failing_rules: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class SourceKind(StrEnum):
    SFTP = "sftp"
    S3 = "s3"


class ObjectOutcome(StrEnum):
    ACCEPTED = "accepted"  # became a ``received`` file
    REJECTED = "rejected"  # intake rejected it (or it was over the size limit)
    DUPLICATE = "duplicate"  # same bytes as an object this source already pulled


class FileSource(Base):
    """Where one client's files arrive from: an SFTP folder or an S3-compatible prefix that
    we poll (ADR 0016). Credentials are stored only encrypted (``credentials_enc``) and are
    never returned or logged."""

    __tablename__ = "file_sources"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_sources_tenant_id"),
        CheckConstraint(_in("kind", SourceKind), name="ck_file_sources_kind"),
        CheckConstraint("interval_minutes >= 1", name="ck_file_sources_interval"),
        _fk("fk_file_sources_client", "client_id", "clients"),
        Index("ix_file_sources_client", "tenant_id", "client_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    host: Mapped[str | None] = mapped_column(String(255))  # sftp: server; s3: endpoint host
    port: Mapped[int | None] = mapped_column(Integer)
    username: Mapped[str | None] = mapped_column(String(200))  # sftp
    bucket: Mapped[str | None] = mapped_column(String(63))  # s3
    endpoint_url: Mapped[str | None] = mapped_column(String(500))  # s3-compatible store
    region: Mapped[str | None] = mapped_column(String(40))  # s3
    path: Mapped[str] = mapped_column(String(500), nullable=False)  # sftp folder / s3 prefix
    file_pattern: Mapped[str] = mapped_column(String(200), nullable=False, default="*",
                                              server_default="*")  # fmt: skip
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15,
                                                  server_default="15")  # fmt: skip
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True,
                                          server_default="true")  # fmt: skip
    host_key: Mapped[str | None] = mapped_column(Text)  # sftp: "ssh-ed25519 AAAA..." (pinned)
    credentials_enc: Mapped[bytes | None] = mapped_column(LargeBinary)  # Fernet, never returned
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))  # a class name, never a secret
    polling_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # claim
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 server_default=func.now())  # fmt: skip


class SourceObject(Base):
    """The ledger: every remote object a source has pulled, by path + size + mtime/etag +
    SHA-256. It survives restarts, so nothing is ingested twice."""

    __tablename__ = "source_objects"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "source_id",
            "path",
            "size_bytes",
            "version",
            name="uq_source_objects_object",
        ),  # fmt: skip
        CheckConstraint(_in("outcome", ObjectOutcome), name="ck_source_objects_outcome"),
        CheckConstraint(
            "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'", name="ck_source_objects_sha256"
        ),  # fmt: skip
        _fk("fk_source_objects_source", "source_id", "file_sources"),
        _fk("fk_source_objects_intake", "intake_id", "intakes"),
        Index("ix_source_objects_sha", "tenant_id", "source_id", "sha256"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = _tenant()
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    path: Mapped[str] = mapped_column(String(800), nullable=False)  # as listed, display only
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[str] = mapped_column(String(100), nullable=False)  # mtime or etag
    sha256: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
    intake_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    moved_to: Mapped[str | None] = mapped_column(String(900))  # NULL = not moved (see note)
    note: Mapped[str | None] = mapped_column(String(500))  # why rejected / why not moved
    seen_at: Mapped[datetime] = _created_at()
