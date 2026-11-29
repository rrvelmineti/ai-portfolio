"""Rule-based routing, used only when the model can't be (error, cap, guard block).

It's intentionally plain: write verbs and other-organisation phrases are refused first, then
keywords pick a portfolio question, then a client name picks client_blockers. The model's
routing is better with odd phrasing; this makes the assistant degrade, not disappear.
"""

from __future__ import annotations

import re

from claims_onboarding.assistant.intents import Intent, Routing

_WRITE = re.compile(
    r"^\W*(?:(?:please|kindly|can you|could you|would you|will you|i want you to|i need you to|"
    r"go ahead and|just)\s+)*(approve|reject|sign\s*off|send|resend|delete|remove|upload|"
    r"create|add|change|edit|update|run|move|resubmit|retry|re-run|rerun|mark|set|close|"
    r"reopen|override|skip|force|grant|revoke|disable|enable)\b",
    re.IGNORECASE,
)
_CROSS = re.compile(
    r"\b(other|another|different|all|every|any)\s+(tenants?|organi[sz]ations?|"
    r"orgs?|customers?|companies|accounts?)\b|\bacross\s+(all\s+)?tenants?\b|"
    r"\bcross[- ]tenant\b",
    re.IGNORECASE,
)
_INTAKE = re.compile(
    r"watch[- ]?folders?|\bsftp\b|\bs3\b|intake|rejected uploads?|"
    r"upload (?:errors?|problems?|failures?)|poll(?:ing)? (?:errors?|failed)",
    re.IGNORECASE,
)
_LETTER = re.compile(r"\bletters?\b", re.IGNORECASE)
_STAGES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"ready (?:for|to) (?:go[- ]live )?sign[- ]?off|awaiting sign[- ]?off", re.I),
        "ready_for_signoff",
    ),
    (re.compile(r"\blive\b|gone live|went live", re.I), "live"),
    (re.compile(r"issues? sent|waiting (?:on|for) (?:the )?client|resubmi", re.I), "issues_sent"),
    (re.compile(r"under review", re.I), "under_review"),
    (re.compile(r"\bmasked\b|\bmasking\b", re.I), "masked"),
    (re.compile(r"\bmapped\b|\bmapping\b", re.I), "mapped"),
    (re.compile(r"(?:no|without) (?:a )?files?|haven'?t sent|not sent", re.I), "no_file"),
    (re.compile(r"\breceived\b", re.I), "received"),
)
_STAGE_QUESTION = re.compile(
    r"\bwhich\b|\bwho\b|\bwhat clients\b|\blist\b|\bhow many\b|\ball\b|\bcount\b|"
    r"\beach (?:stage|status)\b|\bby (?:stage|status)\b|\bbreakdown\b",
    re.IGNORECASE,
)


def route(question: str, client_name: str | None) -> Routing:
    """``client_name`` is the tenant client the question mentions, if code found one."""
    if _CROSS.search(question):
        return Routing(intent=Intent.OUT_OF_SCOPE, refusal="cross_tenant")
    if _WRITE.search(question):
        return Routing(intent=Intent.OUT_OF_SCOPE, refusal="write_request")
    if _INTAKE.search(question):
        return Routing(intent=Intent.INTAKE_PROBLEMS)
    if _LETTER.search(question) and client_name is None:
        return Routing(intent=Intent.LETTERS_PENDING)
    if client_name is not None:
        return Routing(intent=Intent.CLIENT_BLOCKERS, client=client_name)
    if _STAGE_QUESTION.search(question):
        for pattern, stage in _STAGES:
            if pattern.search(question):
                return Routing(intent=Intent.CLIENTS_BY_STAGE, stage=stage)  # type: ignore[arg-type]
        if re.search(r"\b(stage|status)\b", question, re.IGNORECASE):
            return Routing(intent=Intent.CLIENTS_BY_STAGE)
    if re.search(r"\bblock(?:ing|ed|s|ers?)?\b|\bstuck\b|\bwaiting\b", question, re.IGNORECASE):
        return Routing(intent=Intent.CLIENT_BLOCKERS, client=None)
    return Routing(intent=Intent.OUT_OF_SCOPE, refusal="off_topic")


def hard_refusal(question: str) -> Routing | None:
    """A route to refusal if the question is plainly a write or an other-organisation ask.

    The model's route is checked against this, in one direction only: it can turn a route
    into a refusal, never into an answer."""
    if _CROSS.search(question):
        return Routing(intent=Intent.OUT_OF_SCOPE, refusal="cross_tenant")
    if _WRITE.search(question):
        return Routing(intent=Intent.OUT_OF_SCOPE, refusal="write_request")
    return None
