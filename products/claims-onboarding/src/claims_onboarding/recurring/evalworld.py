"""Build and run the recurring-feed evaluation world (ADR 0020; ``docs/recurring-results.md``).

Everything goes through the real service calls, so statuses, guards, four-eyes and audit rows are
the real ones:

1. **Onboard** a client: its corrected week 1 (every planted-error row removed) is ingested,
   mapped from the answer key by the analyst, passes the rules, and a *different* person signs
   it off. The client is live and mapping v1 exists.
2. **Week 2**, corrected, is the first recurring file: it carries v1 and has a renamed and a new
   column, which an analyst reviews and a manager accepts. v2 exists; the baseline is two
   accepted files.
3. **A frozen recurring file** (``synthetic/recurring.py``) is ingested inside a savepoint, the
   checks decide, and the savepoint is rolled back, so each file is judged on its own against the
   same baseline and the order doesn't matter.

No model is used: the gateway is a recorder that always fails, so Phase 5 falls back to its
non-model signals, and the recorded prompts show which columns *would* have been sent.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ai_platform_auth import TenantScope, User
from ai_platform_gateway.errors import ProviderUnavailable
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.models import (
    ClaimsFile,
    Client,
    FileStatus,
    MappingStatus,
    RecurringCheck,
)
from claims_onboarding.recurring import service as recurring
from claims_onboarding.rules import service as rules
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from claims_onboarding.synthetic.profiles import Client as Profile
from claims_onboarding.synthetic.recurring import RECURRING_DIR, Scenario

NOTE = "Reviewed the changed columns and the counts; expected for this client."


class RecordingGateway:
    """A model that is never available: it records what it was asked and fails, so the mapping
    pipeline falls back to heuristics and retrieval. ``prompts`` lists every call."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        self.prompts.append(prompt)
        raise ProviderUnavailable("the evaluation never calls a model")

    def embed(self, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        """No embedding provider either: a settings leak (``MAPPING_EMBEDDER=gemini``) then
        degrades retrieval like a real outage instead of crashing before the model call."""
        raise ProviderUnavailable("the evaluation never calls a model")


@dataclass
class Timed:
    """Wall time spent in ``recurring.on_ingested`` (the checks, not intake)."""

    ms: list[float] = field(default_factory=list)


def _entry(client: int, week: int) -> dict[str, Any]:
    manifest = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
    return next(e for e in manifest["files"] if e["client"] == client and e["week"] == week)


def _key(entry: dict[str, Any]) -> dict[str, str]:
    key = json.loads((SYNTHETIC_DIR / entry["mapping_key"]["path"]).read_text("utf-8"))
    return {c["header"]: c["target"] for c in key["columns"]}


class World:
    def __init__(self, session: Session, scope: TenantScope, ing: Ingestion, analyst: User,
                 manager: User) -> None:  # fmt: skip
        self.s, self.scope, self.ing, self.analyst, self.manager = (
            session, scope, ing, analyst, manager)  # fmt: skip
        self.gateway = RecordingGateway()
        self.timed = Timed()
        self._wrap_timing()

    def _wrap_timing(self) -> None:
        original = recurring.on_ingested
        timed = self.timed

        def wrapped(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            start = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                timed.ms.append((time.perf_counter() - start) * 1000)

        recurring.on_ingested = wrapped

        def restore() -> None:
            recurring.on_ingested = original

        self._restore: Callable[[], None] = restore

    def close(self) -> None:
        self._restore()

    # ------------------------------------------------------------------ intake and review

    def client(self, profile: Profile) -> Client:
        """The client with this code (the demo tenant already has the ten), else a new one."""
        client = self.s.scalar(
            self.scope.apply(select(Client), Client).where(Client.code == profile.code)
        )
        if client is None:
            client = service.create_client(self.s, self.scope, self.analyst, code=profile.code,
                                           name=f"{profile.name} (synthetic)")  # fmt: skip
        client.date_format, client.amount_style = profile.date_format, profile.amount_style
        self.s.flush()
        return client

    def ingest(self, client: Client, name: str, data: bytes) -> ClaimsFile:
        from ai_platform_gateway import set_gateway

        set_gateway(self.gateway)  # type: ignore[arg-type]
        try:
            incoming = IncomingFile(name, data, "upload", self.analyst.id)
            result = pipeline.ingest(self.s, self.scope, self.analyst, client.id, incoming,
                                     self.ing)  # fmt: skip
        finally:
            set_gateway(None)
        if result.file is None:
            raise RuntimeError(f"{name} was rejected: {result.intake.reasons}")
        return result.file

    def review(self, file: ClaimsFile, targets: dict[str, str]) -> None:
        """The analyst settles every column's mapping from the answer key: approve a suggestion
        that is right, reject one that is wrong, and suggest what the key says."""
        columns = service.file_columns(self.s, self.scope, file.id)
        existing = service.file_mappings(self.s, self.scope, file.id)
        if file.status == FileStatus.MASKED:
            service.transition(self.s, self.scope, self.analyst, file.id, FileStatus.MAPPED)
        for column in columns:
            want = targets.get(column.header)
            mine = [m for m in existing if m.file_column_id == column.id]
            if any(m.status == MappingStatus.APPROVED and m.target_field == want for m in mine):
                continue
            for m in mine:
                if m.status == MappingStatus.SUGGESTED:
                    ok = m.target_field == want
                    service.decide_mapping(self.s, self.scope, self.analyst, m.id, approve=ok)
            if want in (None, "unmapped"):
                continue
            if not any(m.status != MappingStatus.REJECTED and m.target_field == want for m in mine):
                m = service.suggest_mapping(
                    self.s,
                    self.scope,
                    self.analyst,
                    file.id,
                    file_column_id=column.id,
                    target_field=want,
                )
                service.decide_mapping(self.s, self.scope, self.analyst, m.id, approve=True)
        service.transition(self.s, self.scope, self.analyst, file.id, FileStatus.UNDER_REVIEW)

    # ------------------------------------------------------------------ the baseline

    def onboard(self, profile: Profile) -> tuple[Client, ClaimsFile]:
        """Week 1, corrected, from first file to live (a different person signs it off)."""
        from claims_onboarding.demo_story import corrected_file

        client = self.client(profile)
        entry = _entry(profile.number, 1)
        name, data = corrected_file(profile, entry)
        file = self.ingest(client, name, data)
        service.transition(self.s, self.scope, self.analyst, file.id, FileStatus.MASKED)
        self.review(file, _key(entry))
        summary = rules.run_rules(self.s, self.scope, self.analyst, file.id, self.ing.file_keys)
        if summary["failing_blockers"]:
            raise RuntimeError(f"{profile.code} week 1 still fails a blocker rule")
        service.transition(self.s, self.scope, self.analyst, file.id, FileStatus.READY_FOR_SIGNOFF)
        service.sign_off(self.s, self.scope, self.manager, file.id, approve=True)
        return client, file

    def week2(self, profile: Profile, client: Client, *, corrected: bool) -> ClaimsFile:
        """The first recurring file. Corrected: reviewed and accepted by a manager (v2).
        Raw: left as the checks leave it, with its planted errors."""
        from claims_onboarding.demo_story import corrected_file

        entry = _entry(profile.number, 2)
        if corrected:
            name, data = corrected_file(profile, entry)
        else:
            name = entry["path"].rsplit("/", 1)[1]
            data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
        file = self.ingest(client, name, data)
        if not corrected:
            return file
        self.review(file, _key(entry))
        rules.run_rules(self.s, self.scope, self.analyst, file.id, self.ing.file_keys)
        recurring.accept_exception(self.s, self.scope, self.manager, file.id, note=NOTE)
        return file

    # ------------------------------------------------------------------ one frozen file

    def run_scenario(self, scenario: Scenario, client: Client) -> dict[str, Any]:
        """Ingest one frozen file in a savepoint and report what the checks decided."""
        path = (
            RECURRING_DIR
            / scenario.client.slug
            / f"week{scenario.week}{scenario.client.fmt.extension}"
        )
        before = len(self.gateway.prompts)
        timings = len(self.timed.ms)
        with self.s.begin_nested() as savepoint:
            file = self.ingest(client, path.name, path.read_bytes())
            check = recurring.get_check(self.s, self.scope, file.id)
            if check is None:
                raise RuntimeError("a client with a mapping version must get a check")
            report = describe(check, file)
            report["model_prompts"] = self.gateway.prompts[before:]
            report["check_ms"] = round(sum(self.timed.ms[timings:]), 1)
            savepoint.rollback()
        return report


def describe(check: RecurringCheck, file: ClaimsFile) -> dict[str, Any]:
    kinds = [str(r["kind"]) for r in check.reasons]
    return {
        "outcome": str(check.outcome), "status": str(file.status), "reasons": kinds,
        "reason_details": [dict(r) for r in check.reasons], "columns": check.columns,
        "carried": check.carried, "changed": check.changed, "rows": file.row_count,
        "schema_counts": check.schema_diff.get("counts", {}),
        "schema_columns": check.schema_diff.get("columns", []),
        "drift_flags": [f for f in check.drift.get("flags", [])],
    }  # fmt: skip
