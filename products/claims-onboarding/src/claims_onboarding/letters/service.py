"""Draft, edit and approve an issue letter (ADR 0017).

- **Draft** (analyst or manager): from a file at ``rules_run`` with at least one failing
  blocker, or automatically from a rejected go-live sign-off that sends the file back to the
  client (prefilled with the reason).
- **Edit** (analyst or manager, drafts only): the summary, each "how to fix" and the closing.
  Every edit is a new revision with its author; facts (rule, counts, row numbers) can't be
  edited.
- **Approve** (manager only): not anyone who wrote any revision; the final text, edits
  included, must contain nothing the PII detector finds; the rule results must be the ones
  the draft was written from. Approval freezes the HTML and PDF and moves the file to
  ``issues_sent``: the only way into that status.
"""

from __future__ import annotations

import copy
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from ai_platform_auth import Conflict, NotFound, PermissionDenied, Role, TenantScope, User
from ai_platform_auth.service import role_allows
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.letters import build
from claims_onboarding.letters import template as T
from claims_onboarding.models import (
    ClaimsFile,
    FileStatus,
    IssueLetter,
    IssueLetterRevision,
    LetterSource,
    LetterStatus,
    Severity,
)
from claims_onboarding.status import check_transition


class PiiFound(Conflict):
    """The letter text contains something the PII detector flags (409). Names the kinds
    found, never the text."""

    def __init__(self, kinds: list[str]) -> None:
        self.kinds = kinds
        super().__init__("the letter text contains personal information "
                         f"({', '.join(kinds)}): remove it before approving")  # fmt: skip


_WEEKDAYS = (
    "monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|"
    "thurs|fri|sat|sun"
)
_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|"
    "december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
_NUMBER_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|couple|few|several"
_RELATIVE = (
    "today|tomorrow|yesterday|tonight|now|this|next|last|coming|following|previous|week|"
    "weeks|weekend|month|months|year|years|day|days|hour|hours|business|working|"
    "calendar|end|of|the|by|within|in|before|after|on|a|an|morning|afternoon|evening|"
    "noon|midnight|early|late|mid|close|cob|eod|eow"
)
_BENIGN_WORD = re.compile(rf"^(?:{_WEEKDAYS}|{_MONTHS}|{_NUMBER_WORDS}|{_RELATIVE})$")
# a duration such as "5 business days" or "2 weeks": digits are fine there, a date is not
_DURATION = re.compile(
    r"\b\d{1,2}(?:\s+(?:business|working|calendar))?\s+(?:hours?|days?|weeks?|months?)\b"
)


def benign_time_phrase(phrase: str) -> bool:
    """True for wording about *when* that isn't a date: weekday and month names, relative
    deadlines ("by Friday", "next week", "within 5 business days"). Anything with an explicit
    date in it (a month with a day, 3/4/2026, 2026-05-17, an ordinal like 3rd) is not."""
    text = _DURATION.sub(" ", phrase.lower())
    words = re.findall(r"[a-z]+|\d+(?:st|nd|rd|th)?|\S", text)
    return all(_BENIGN_WORD.match(w) for w in words if w.strip(" ,.;:-"))


def pii_findings(text: str) -> list[str]:
    """The kinds of personal information the detector finds in ``text`` (HIPAA Safe Harbor
    entities included), as sorted entity names. A date-and-time hit that is only a weekday,
    a month name or a relative deadline is not personal data: an analyst has to be able to
    write "please send the corrected file by Friday"."""
    from ai_platform_guardrails.pii.engine import detect
    from ai_platform_guardrails.pii.masking import get_config

    return sorted(
        {
            d.entity
            for d in detect(text, get_config(), safe_harbor=True)
            if not (d.entity == "DATE_TIME" and benign_time_phrase(text[d.start : d.end]))
        }
    )


# Entity kinds the detector finds by *guessing from words* (names, places, dates, groups). A
# client's column headings often look like these ("Patient Birth Dt" reads as a person), so
# headings and rule labels are checked for the structured kinds only (emails, phones, ids,
# numbers); every word an analyst can write is checked for everything.
NAME_LIKE = frozenset({"PERSON", "LOCATION", "DATE_TIME", "NRP", "ORGANIZATION", "AGE"})


def letter_findings(content: dict[str, Any]) -> list[str]:
    """What the PII detector finds in the final letter. The numbers (rows, counts) are typed
    integers, not text. Three kinds of text are told apart (ADR 0025):

    - **fixed template wording** (the summary exactly as the template writes it, the standard
      closing, the standard "how to fix" lines): validated once by a test, so only the
      *structured* kinds are checked in it, never the guessed name-like ones (a short client
      code such as ``C3`` reads as a person to the light profile's small model);
    - **inserted data** (client code, rule texts, column headings): structured kinds only;
    - **analyst edits** and a reviewer's note: every kind, always.
    """
    fixed: list[str] = []
    edited: list[str] = []
    note = T.summary_note(content)
    if note is None:
        edited.append(content["summary"])
    else:
        fixed.append(content["summary"].replace(note, " ") if note else content["summary"])
        if note:
            edited.append(note)
    (fixed if content["closing"] == T.CLOSING else edited).append(content["closing"])
    for i in content["issues"]:
        (fixed if i["fix"] in T.FIXED_FIXES else edited).append(i["fix"])
    labels = "\n".join([content["client_code"], *(i["rule"] for i in content["issues"]),
                        *(i["column"] or "" for i in content["issues"])])  # fmt: skip
    structured = set(pii_findings("\n".join([*fixed, labels]))) - NAME_LIKE
    return sorted(set(pii_findings("\n".join(edited))) | structured)


def get_letter(session: Session, scope: TenantScope, file_id: uuid.UUID) -> IssueLetter:
    service.get_file(session, scope, file_id)  # 404 for another tenant's file
    letter = session.scalar(scope.apply(select(IssueLetter), IssueLetter)
                            .where(IssueLetter.file_id == file_id))  # fmt: skip
    if letter is None:
        raise NotFound("this file has no issue letter yet")
    return letter


def revisions(session: Session, scope: TenantScope,
              letter_id: uuid.UUID) -> list[IssueLetterRevision]:  # fmt: skip
    return list(session.scalars(scope.apply(select(IssueLetterRevision), IssueLetterRevision)
                                .where(IssueLetterRevision.letter_id == letter_id)
                                .order_by(IssueLetterRevision.revision)))  # fmt: skip


def _store(session: Session, scope: TenantScope, letter: IssueLetter, content: dict[str, Any],
           editor: User | None) -> None:  # fmt: skip
    letter.content = content
    letter.body = build.to_text(content)
    letter.updated_at = datetime.now(UTC)
    session.flush()
    session.add(IssueLetterRevision(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, letter_id=letter.id,
        revision=letter.revision, content=content, edited_by=editor.id if editor else None,
    ))  # fmt: skip
    session.flush()


def _new(
    session: Session,
    scope: TenantScope,
    file: ClaimsFile,
    content: dict[str, Any],
    source: str,
    author: User | None,
    signoff_id: uuid.UUID | None,
) -> IssueLetter:
    letter = IssueLetter(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id, status=LetterStatus.DRAFT,
        source=source, signoff_id=signoff_id, template_version=T.TEMPLATE_VERSION, revision=1,
        content=content, body=build.to_text(content), created_by=author.id if author else None,
    )  # fmt: skip
    session.add(letter)
    session.flush()
    session.add(IssueLetterRevision(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, letter_id=letter.id, revision=1,
        content=content, edited_by=author.id if author else None,
    ))  # fmt: skip
    session.flush()
    return letter


def draft(session: Session, scope: TenantScope, actor: User, file_id: uuid.UUID) -> IssueLetter:
    """Draft the letter for a file at ``rules_run`` that has failing blockers."""
    file = service._get(session, scope, ClaimsFile, file_id, lock=True)  # noqa: SLF001
    if file.status != FileStatus.RULES_RUN:
        raise Conflict(f"a letter is drafted for a file at rules_run (this one is {file.status})")
    existing = session.scalar(scope.apply(select(IssueLetter.id), IssueLetter)
                              .where(IssueLetter.file_id == file.id))  # fmt: skip
    if existing is not None:
        raise Conflict("this file already has an issue letter: edit it instead")
    content = build.build_content(session, scope, file.id, source=LetterSource.RULES)
    if not any(i["severity"] == Severity.BLOCKER for i in content["issues"]):
        raise Conflict("no blocker rule failed on this file: there is nothing to send")
    letter = _new(session, scope, file, content, LetterSource.RULES, actor, None)
    service._audit(session, scope, actor, "claims.letter.drafted", "claims_file",  # noqa: SLF001
                   file.id, letter_id=letter.id, template_version=T.TEMPLATE_VERSION,
                   issues=len(content["issues"]))  # fmt: skip
    return letter


def draft_from_rejection(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
                         signoff_id: uuid.UUID, reason: str) -> IssueLetter:  # fmt: skip
    """Called by the sign-off when a rejection sends the file back to the client: a draft
    prefilled with the reason. The system wrote it, so the manager who rejected is not
    counted as its editor. The file stays at ``ready_for_signoff`` until it is approved."""
    content = build.build_content(session, scope, file.id, source=LetterSource.SIGNOFF_REJECTION,
                                  reason=reason)  # fmt: skip
    letter = _new(session, scope, file, content, LetterSource.SIGNOFF_REJECTION, None, signoff_id)
    service._audit(
        session,
        scope,
        actor,
        "claims.letter.drafted",
        "claims_file",  # noqa: SLF001
        file.id,
        letter_id=letter.id,
        template_version=T.TEMPLATE_VERSION,
        issues=len(content["issues"]),
        source=str(LetterSource.SIGNOFF_REJECTION),
    )
    return letter


def has_pending(session: Session, scope: TenantScope, file_id: uuid.UUID) -> bool:
    return (
        session.scalar(
            scope.apply(select(IssueLetter.id), IssueLetter).where(
                IssueLetter.file_id == file_id, IssueLetter.status == LetterStatus.DRAFT
            )
        )
        is not None
    )


def edit(session: Session, scope: TenantScope, actor: User, file_id: uuid.UUID, *,
         summary: str | None = None, closing: str | None = None,
         fixes: dict[str, str] | None = None) -> IssueLetter:  # fmt: skip
    """Change the wording of a draft (new revision, audited)."""
    letter = get_letter(session, scope, file_id)
    session.refresh(letter, with_for_update=True)
    if letter.status != LetterStatus.DRAFT:
        raise Conflict("an approved letter can't be changed")
    content = copy.deepcopy(letter.content)
    changed: list[str] = []
    for name, new in (("summary", summary), ("closing", closing)):
        if new is not None:
            content[name] = _clean(new, name)
            changed.append(name)
    by_key = {i["key"]: i for i in content["issues"]}
    for key, text in (fixes or {}).items():
        if key not in by_key:
            raise Conflict(f"this letter has no issue with key {key!r}")
        by_key[key]["fix"] = _clean(text, f"fix for {key}")
        changed.append(f"fix:{key}")
    if not changed or content == letter.content:
        raise Conflict("nothing to change")
    letter.revision += 1
    _store(session, scope, letter, content, actor)
    service._audit(
        session,
        scope,
        actor,
        "claims.letter.edited",
        "claims_file",  # noqa: SLF001
        file_id,
        letter_id=letter.id,
        revision=letter.revision,
        fields=changed,
    )
    return letter


def _clean(text: str, what: str) -> str:
    value = text.strip()
    if not value:
        raise Conflict(f"the {what} can't be empty")
    if len(value) > T.MAX_TEXT:
        raise Conflict(f"the {what} is longer than {T.MAX_TEXT} characters")
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise Conflict(f"the {what} contains control characters")
    return value


def approve(session: Session, scope: TenantScope, actor: User, file_id: uuid.UUID) -> IssueLetter:
    """A manager approves the letter: it is frozen as HTML and PDF and the file moves to
    ``issues_sent``."""
    if not role_allows(actor.role, Role.MANAGER):
        raise PermissionDenied("only a manager (admin) can approve an issue letter")
    file = service._get(session, scope, ClaimsFile, file_id, lock=True)  # noqa: SLF001
    letter = get_letter(session, scope, file_id)
    session.refresh(letter, with_for_update=True)
    if letter.status != LetterStatus.DRAFT:
        raise Conflict("this letter is already approved")
    authors = {r.edited_by for r in revisions(session, scope, letter.id)}
    if actor.id in authors:
        raise PermissionDenied("you wrote part of this letter, so you can't approve it: "
                               "another manager must")  # fmt: skip
    expected = (
        FileStatus.RULES_RUN
        if letter.source == LetterSource.RULES
        else FileStatus.READY_FOR_SIGNOFF
    )
    if file.status != expected:
        raise Conflict(f"this letter needs the file at {expected} (it is {file.status})")
    content = letter.content
    if letter.source == LetterSource.RULES:
        current = build.facts_hash(build.facts(session, scope, file.id))
        if current != content["facts_hash"]:
            raise Conflict("the rule results changed since this letter was drafted: "
                           "draft it again from the current results")  # fmt: skip
    text = build.to_text(content)
    if found := letter_findings(content):
        service._audit(
            session,
            scope,
            actor,
            "claims.letter.blocked",
            "claims_file",  # noqa: SLF001
            file.id,
            letter_id=letter.id,
            kinds=found,
        )
        raise PiiFound(found)
    check_transition(FileStatus(file.status), FileStatus.ISSUES_SENT)
    letter.body = text
    letter.html = build.to_html(content)
    letter.pdf = build.to_pdf(content)
    letter.status = LetterStatus.APPROVED
    letter.approved_by = actor.id
    letter.approved_at = datetime.now(UTC)
    letter.updated_at = letter.approved_at
    session.flush()
    service._audit(session, scope, actor, "claims.letter.approved", "claims_file",  # noqa: SLF001
                   file.id, letter_id=letter.id, revision=letter.revision,
                   template_version=letter.template_version)  # fmt: skip
    service._set_status(session, scope, actor, file, FileStatus.ISSUES_SENT,  # noqa: SLF001
                        reason="issue letter approved")  # fmt: skip
    return letter
