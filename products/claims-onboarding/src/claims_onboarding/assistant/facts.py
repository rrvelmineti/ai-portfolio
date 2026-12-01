"""Fact sheets: the only data the assistant's model ever sees (ADR 0019).

Each ``build_*`` function runs read-only, tenant-scoped queries and returns numbered
``Fact`` lines. A fact is one plain sentence with the numbers it needs, a screen link and,
for blockers, the next step and who does it. Nothing here is a claim row or a cell value: it
is statuses, counts, rule texts, headings of rules, client names and staff-written reasons
(which the caller fences and the gateway masks).

Deliberately no timestamps in fact text: it keeps answers stable and cacheable, and the
numbers a model may repeat are exactly the ones written here.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ai_platform_auth import TenantScope
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding.models import (
    ClaimsFile,
    Client,
    ColumnMapping,
    FileSource,
    FileStatus,
    GoLiveSignoff,
    Intake,
    IntakeStatus,
    IssueLetter,
    LetterSource,
    LetterStatus,
    MappingStatus,
    OutboxEvent,
    OutboxStatus,
    RuleDefinition,
    RuleResult,
    Severity,
    SignoffDecision,
)

RECENT_DAYS = 14
LIST_LIMIT = 30
REASON_CHARS = 300


@dataclass(frozen=True)
class Fact:
    id: str  # F1, F2, ... in sheet order
    key: str  # stable meaning ("rule:claim_required", "letter_draft"), for tests and eval
    text: str
    blocking: bool = False
    link: str | None = None  # a relative screen link, e.g. /ui/rules?file=<uuid>
    next_step: str | None = None  # plain words: what happens next and who does it


@dataclass
class FactSheet:
    intent: str
    title: str
    facts: list[Fact] = field(default_factory=list)
    client: Client | None = None

    def add(self, key: str, text: str, *, blocking: bool = False, link: str | None = None,
            next_step: str | None = None) -> None:  # fmt: skip
        self.facts.append(Fact(f"F{len(self.facts) + 1}", key, oneline(text, 600), blocking, link,
                               next_step))  # fmt: skip

    @property
    def blockers(self) -> list[Fact]:
        return [f for f in self.facts if f.blocking]

    def prompt_payload(self) -> list[dict[str, object]]:
        """What the model is shown: id, text, blocking. No links, no keys, no uuids."""
        return [{"id": f.id, "text": f.text, "blocking": f.blocking} for f in self.facts]


QUOTE_OPEN, QUOTE_CLOSE = "\u00ab", "\u00bb"  # « »: wraps staff-written free text in a fact


def oneline(text: str, limit: int = 500) -> str:
    """One line, no control characters, bounded."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]+", " ", text).split())[:limit]


def clean(text: str, limit: int = 500) -> str:
    """Staff-written text as one bounded line, without the quote markers (so it can't forge
    the end of a quoted span)."""
    return oneline(text.replace(QUOTE_OPEN, " ").replace(QUOTE_CLOSE, " "), limit)


def quoted(text: str, limit: int = REASON_CHARS) -> str:
    """Staff-written free text, marked so the number check ignores anything inside it."""
    return f"{QUOTE_OPEN}{clean(text, limit)}{QUOTE_CLOSE}"


WITHHELD = "(withheld from the model on this profile: open the sign-off screen to read it)"


def staff_text(text: str) -> str:
    """Staff-written free text for a fact. On the light profile (ADR 0024) it is *never* given
    to a model: names are the weakest detection there, so the model gets structured facts only
    and a pointer to the screen where a person can read the words."""
    from claims_onboarding.summary import deploy_profile  # noqa: PLC0415

    return WITHHELD if deploy_profile() == "light" else quoted(text)


def without_quotes(text: str) -> str:
    """``text`` with every quoted staff-text span removed."""
    return re.sub(f"{QUOTE_OPEN}[^{QUOTE_CLOSE}]*{QUOTE_CLOSE}", " ", text)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


# What each status means for the person asking: (what's pending, who acts, screen).
# Every FileStatus must be here (a test checks both ways).
STATUS_WAIT: dict[FileStatus, tuple[str, str, str]] = {
    FileStatus.RECEIVED: ("The file hasn't been privacy-masked yet, so mapping can't start.",
                          "Review the privacy report and mask the file (analyst).", "privacy"),
    FileStatus.MASKED: ("Column mapping isn't finished.",
                        "Approve or reject the suggested mappings (analyst).", "mapping"),
    FileStatus.MAPPED: ("Mappings are waiting for review.",
                        "Review and approve the mappings (analyst).", "mapping"),
    FileStatus.UNDER_REVIEW: ("Mappings are approved but the rules haven't been run.",
                              "Run the rules on the file (analyst).", "rules"),
    FileStatus.RULES_RUN: ("The rules have run and the file hasn't moved on yet.",
                           "Draft the issue letter, or send the file for sign-off.", "rules"),
    FileStatus.ISSUES_SENT: (
        "The client was told what to fix and hasn't sent a corrected file.",
        "Wait for the client's corrected file, then register it (analyst).", "rules"),
    FileStatus.READY_FOR_SIGNOFF: (
        "The file passed every blocker rule and is waiting for go-live sign-off.",
        "A manager signs off (not the person who approved the mappings).", "signoff"),
    FileStatus.LIVE: ("", "", "signoff"),
    FileStatus.ACCEPTED: ("", "", "exceptions"),
}  # fmt: skip

PAGE = {"privacy": "privacy", "mapping": "mapping", "rules": "rules", "signoff": "signoff",
        "intake": "intake", "exceptions": "exceptions"}  # fmt: skip


def file_link(page: str, file_id: uuid.UUID) -> str:
    return f"/ui/{PAGE[page]}?file={file_id}"


# ---------------------------------------------------------------- lookups


def latest_files(session: Session, scope: TenantScope) -> dict[uuid.UUID, tuple[ClaimsFile, int]]:
    """client_id -> (its newest file, how many files it has)."""
    files = session.scalars(scope.apply(select(ClaimsFile), ClaimsFile)
                            .order_by(ClaimsFile.client_id, ClaimsFile.sequence)).all()  # fmt: skip
    out: dict[uuid.UUID, tuple[ClaimsFile, int]] = {}
    counts = Counter(f.client_id for f in files)
    for f in files:
        out[f.client_id] = (f, counts[f.client_id])
    return out


def clients(session: Session, scope: TenantScope) -> Sequence[Client]:
    return session.scalars(scope.apply(select(Client), Client).order_by(Client.code)).all()


# ---------------------------------------------------------------- client_blockers


def build_client_blockers(session: Session, scope: TenantScope, client: Client) -> FactSheet:
    sheet = FactSheet("client_blockers", f"What is blocking {client.name}", client=client)
    target = (
        f" Go-live target: {client.go_live_target.isoformat()}." if client.go_live_target else ""
    )
    sheet.add("client", f"{client.name} (code {client.code}) is {client.status}.{target}")
    files = session.scalars(scope.apply(select(ClaimsFile), ClaimsFile)
                            .where(ClaimsFile.client_id == client.id)
                            .order_by(ClaimsFile.sequence)).all()  # fmt: skip
    if not files:
        sheet.add(
            "no_file",
            "No claims file has been received for this client yet.",
            blocking=True,
            link="/ui/intake",
            next_step="Upload the first file or set a watch folder up (analyst).",
        )
    else:
        latest = files[-1]
        status = FileStatus(latest.status)
        rows = f", {latest.row_count} rows" if latest.row_count is not None else ""
        sheet.add("latest_file", f"The latest file is {latest.filename} (file {latest.sequence} "
                  f"of {len(files)}{rows}), at status '{status}'.",
                  link=file_link(STATUS_WAIT[status][2], latest.id))  # fmt: skip
        _status_facts(session, scope, sheet, client, latest, status)
    _attention_facts(session, scope, sheet, client, no_file=not files)
    blockers = len(sheet.blockers)
    sheet.add("overview", f"{_plural(blockers, 'open blocker')} found for this client."
              if blockers else "Nothing is blocking this client.")  # fmt: skip
    return sheet


def _status_facts(session: Session, scope: TenantScope, sheet: FactSheet, client: Client,
                  file: ClaimsFile, status: FileStatus) -> None:  # fmt: skip
    wait, step, page = STATUS_WAIT[status]
    link = file_link(page, file.id)
    if status in (FileStatus.LIVE, FileStatus.ACCEPTED):
        done = "live" if status == FileStatus.LIVE else "accepted"
        sheet.add(done, f"This file is {done}: nothing is waiting on it.", link=link)
        return
    if status in (FileStatus.MASKED, FileStatus.MAPPED):
        counts = Counter(session.scalars(scope.apply(select(ColumnMapping.status), ColumnMapping)
                                         .where(ColumnMapping.file_id == file.id)))  # fmt: skip
        approved, waiting = counts[MappingStatus.APPROVED], counts[MappingStatus.SUGGESTED]
        rejected = counts[MappingStatus.REJECTED]
        sheet.add("mappings", f"{wait} {approved} mappings are approved, {waiting} are waiting "
                  f"for a decision and {rejected} were rejected.", blocking=True, link=link,
                  next_step=step)  # fmt: skip
    elif status == FileStatus.ISSUES_SENT:
        _rule_facts(session, scope, sheet, file, link, blocking_failures=True)
        letter = _letter(session, scope, file.id)
        if letter is not None and letter.status == LetterStatus.APPROVED:
            text = f"The issue letter was approved (revision {letter.revision}). {wait}"
            sheet.add("letter_approved", text, blocking=True, link=link, next_step=step)
        else:
            sheet.add("waiting_on_client", wait, blocking=True, link=link, next_step=step)
    elif status == FileStatus.READY_FOR_SIGNOFF:
        sheet.add("signoff_pending", wait, blocking=True, link=link, next_step=step)
        letter = _letter(session, scope, file.id)
        if (
            letter is not None
            and letter.status == LetterStatus.DRAFT
            and (letter.source == LetterSource.SIGNOFF_REJECTION)
        ):
            sheet.add("letter_draft", "A go-live sign-off was rejected and the letter telling the "
                      "client is a draft: the file moves to issues sent when a manager approves "
                      "that letter.", blocking=True, link=file_link("rules", file.id),
                      next_step="A manager approves the letter (not its editor).")  # fmt: skip
        _rule_facts(session, scope, sheet, file, link, blocking_failures=False)
    else:
        sheet.add(f"wait:{status}", wait, blocking=True, link=link, next_step=step)
        _rule_facts(session, scope, sheet, file, link, blocking_failures=True)
    last = session.scalars(scope.apply(select(GoLiveSignoff), GoLiveSignoff)
                           .where(GoLiveSignoff.file_id == file.id)
                           .order_by(GoLiveSignoff.signed_at.desc()).limit(1)).first()  # fmt: skip
    if last is not None and last.decision == SignoffDecision.REJECTED:
        sheet.add("last_signoff", "The last go-live sign-off was rejected. The reason given: "
                  f"{staff_text(last.reason)}.", link=link)  # fmt: skip


def _letter(session: Session, scope: TenantScope, file_id: uuid.UUID) -> IssueLetter | None:
    return session.scalars(scope.apply(select(IssueLetter), IssueLetter)
                           .where(IssueLetter.file_id == file_id)).first()  # fmt: skip


def _rule_facts(session: Session, scope: TenantScope, sheet: FactSheet, file: ClaimsFile,
                link: str, *, blocking_failures: bool) -> None:  # fmt: skip
    rows = session.execute(
        select(RuleResult, RuleDefinition)
        .join(RuleDefinition, RuleDefinition.id == RuleResult.rule_definition_id)
        .where(
            RuleResult.tenant_id == scope.tenant_id,
            RuleDefinition.tenant_id == scope.tenant_id,
            RuleResult.file_id == file.id,
            RuleResult.failed_rows > 0,
        )
        .order_by(RuleDefinition.target_field, RuleDefinition.rule_key)
    ).all()
    warnings = 0
    for result, rule in rows:
        if result.severity == Severity.BLOCKER:
            if blocking_failures:
                note = f" ({clean(result.note, 120)})" if result.note else ""
                text = (
                    f"The blocker rule '{clean(rule.rule_text, 150)}' on field "
                    f"{rule.target_field} failed on {result.failed_rows} rows{note}."
                )
                sheet.add(
                    f"rule:{rule.rule_key}",
                    text,
                    blocking=True,
                    link=link,
                    next_step="The client fixes these rows and sends a corrected file.",
                )
        else:
            warnings += 1
    if warnings:
        sheet.add("warnings", f"{_plural(warnings, 'warning rule')} failed on this file; "
                  "warnings don't block go-live.", link=link)  # fmt: skip


def _attention_facts(session: Session, scope: TenantScope, sheet: FactSheet, client: Client,
                     *, no_file: bool) -> None:  # fmt: skip
    for src in session.scalars(scope.apply(select(FileSource), FileSource)
                               .where(FileSource.client_id == client.id,
                                      FileSource.last_error.is_not(None))
                               .order_by(FileSource.name)):  # fmt: skip
        sheet.add(f"source_error:{src.name}", f"The {src.kind} watch folder '{src.name}' failed on "
                  f"its last poll with {clean(src.last_error or '', 120)}.", blocking=no_file,
                  link="/ui/intake", next_step="Check the source settings (analyst).")  # fmt: skip
    since = datetime.now(UTC) - timedelta(days=RECENT_DAYS)
    rejected = session.scalars(scope.apply(select(Intake), Intake)
                               .where(Intake.client_id == client.id,
                                      Intake.status == IntakeStatus.REJECTED,
                                      Intake.created_at >= since)
                               .order_by(Intake.created_at.desc())).all()  # fmt: skip
    if rejected:
        reasons = "; ".join(dict.fromkeys(clean(r, 80) for i in rejected[:3] for r in i.reasons))
        verb = "was" if len(rejected) == 1 else "were"
        tail = f": {reasons}" if reasons else ""
        text = (
            f"{_plural(len(rejected), 'upload')} for this client {verb} rejected in the "
            f"last {RECENT_DAYS} days{tail}."
        )
        sheet.add("intake_rejected", text, blocking=no_file, link="/ui/intake")


# ---------------------------------------------------------------- portfolio questions


def build_clients_by_stage(session: Session, scope: TenantScope,
                           stage: str | None) -> FactSheet:  # fmt: skip
    sheet = FactSheet("clients_by_stage",
                      "Clients by stage" if stage is None else f"Clients at '{stage}'")  # fmt: skip
    latest = latest_files(session, scope)
    rows = [(c, latest.get(c.id)) for c in clients(session, scope)]
    labelled = [(c, str(FileStatus(f[0].status)) if f else "no_file", f) for c, f in rows]
    if stage is None:
        tally = Counter(label for _, label, _ in labelled)
        for label in [*[s.value for s in FileStatus], "no_file"]:
            n = tally[label]
            if n:
                what = "has no file yet" if n == 1 else "have no file yet"
                if label != "no_file":
                    what = f"{'is' if n == 1 else 'are'} at status '{label}'"
                sheet.add(f"tally:{label}", f"{_plural(n, 'client')} {what}.")
        if not labelled:
            sheet.add("none", "There are no clients yet.")
        return sheet
    match = [(c, f) for c, label, f in labelled if label == stage]
    if stage == "no_file":
        what = "has no file yet" if len(match) == 1 else "have no file yet"
    else:
        what = f"has a latest file at status '{stage}'"
        what = what if len(match) == 1 else what.replace("has a", "have a")
    if match:
        sheet.add("count", f"{_plural(len(match), 'client')} {what}.")
    else:
        sheet.add("count", f"No clients {what.replace('has ', 'have ')}.")
    for c, f in match[:LIST_LIMIT]:
        detail = f"latest file {f[0].filename} (file {f[0].sequence})" if f else "no file yet"
        link = file_link(STATUS_WAIT[FileStatus(f[0].status)][2], f[0].id) if f else "/ui/clients"
        sheet.add(f"client:{c.code}", f"{c.name} (code {c.code}): {detail}.", link=link)
    if len(match) > LIST_LIMIT:
        sheet.add("more", f"{len(match) - LIST_LIMIT} more clients are not listed here.")
    return sheet


def build_letters_pending(session: Session, scope: TenantScope) -> FactSheet:
    sheet = FactSheet("letters_pending", "Issue letters awaiting manager approval")
    rows = session.execute(
        select(IssueLetter, ClaimsFile, Client)
        .join(ClaimsFile, ClaimsFile.id == IssueLetter.file_id)
        .join(Client, Client.id == ClaimsFile.client_id)
        .where(
            IssueLetter.tenant_id == scope.tenant_id,
            ClaimsFile.tenant_id == scope.tenant_id,
            Client.tenant_id == scope.tenant_id,
            IssueLetter.status == LetterStatus.DRAFT,
        )
        .order_by(Client.code)
    ).all()
    if not rows:
        sheet.add("none", "No issue letters are awaiting approval.")
        return sheet
    sheet.add("count", f"{_plural(len(rows), 'issue letter')} "
              f"{'is' if len(rows) == 1 else 'are'} awaiting manager approval.")  # fmt: skip
    for letter, file, client in rows[:LIST_LIMIT]:
        why = (
            "drafted after a rejected go-live sign-off"
            if letter.source == LetterSource.SIGNOFF_REJECTION
            else "drafted from the rule results"
        )
        sheet.add(f"letter:{client.code}", f"{client.name} (code {client.code}): the letter for "
                  f"file {file.sequence} (revision {letter.revision}) was {why} and is a draft.",
                  blocking=True, link=file_link("rules", file.id),
                  next_step="A manager approves it (not the person who edited it).")  # fmt: skip
    return sheet


def build_intake_problems(session: Session, scope: TenantScope) -> FactSheet:
    sheet = FactSheet("intake_problems", "Watch-folder errors and rejected uploads")
    by_id = {c.id: c for c in clients(session, scope)}
    broken = session.scalars(scope.apply(select(FileSource), FileSource)
                             .where(FileSource.last_error.is_not(None))).all()  # fmt: skip
    # by the client's code, then the source's name: never by a random id, so the same data
    # always gives the same facts in the same order (prompts, and so the cache, depend on it)
    for src in sorted(broken, key=lambda x: (by_id[x.client_id].code if x.client_id in by_id
                                             else "", x.name)):  # fmt: skip
        owner = by_id.get(src.client_id)
        who = f"{owner.name} (code {owner.code})" if owner else "A client"
        sheet.add(
            f"source_error:{src.name}",
            f"{who}: the {src.kind} watch folder '{src.name}' "
            f"failed on its last poll with {clean(src.last_error or '', 120)}.",
            blocking=True,
            link="/ui/intake",
            next_step="Check the source settings (analyst).",
        )
    since = datetime.now(UTC) - timedelta(days=RECENT_DAYS)
    per_client = session.execute(
        select(Intake.client_id, func.count())
        .where(
            Intake.tenant_id == scope.tenant_id,
            Intake.status == IntakeStatus.REJECTED,
            Intake.created_at >= since,
        )
        .group_by(Intake.client_id)
    ).all()
    for client_id, n in sorted(per_client, key=lambda r: by_id[r[0]].code if r[0] in by_id else ""):
        owner = by_id.get(client_id)
        who = f"{owner.name} (code {owner.code})" if owner else "A client"
        sheet.add(f"intake_rejected:{owner.code if owner else client_id}",
                  f"{who}: {_plural(int(n), 'upload')} rejected in the last {RECENT_DAYS} days.",
                  blocking=True, link="/ui/intake")  # fmt: skip
    dead = session.scalar(scope.apply(select(func.count()).select_from(OutboxEvent), OutboxEvent)
                          .where(OutboxEvent.status == OutboxStatus.DEAD)) or 0  # fmt: skip
    if dead:
        sheet.add("dead_notifications", f"{_plural(int(dead), 'notification')} could not be "
                  "delivered after the maximum number of tries.")  # fmt: skip
    if not sheet.facts:
        sheet.add("none", "No watch-folder errors or rejected uploads were found.")
    else:
        sheet.add("count", f"{_plural(len(sheet.blockers), 'problem')} found.")
    return sheet


__all__ = [
    "Fact",
    "FactSheet",
    "STATUS_WAIT",
    "build_clients_by_stage",
    "build_client_blockers",
    "build_intake_problems",
    "build_letters_pending",
    "clean",
    "clients",
    "latest_files",
]
