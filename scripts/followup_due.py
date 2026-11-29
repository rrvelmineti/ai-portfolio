"""Build the follow-up issue for a client's "issues sent" notification (ADR 0017).

Run by ``.github/workflows/claims-followup.yml``, which receives the inputs from the claims
app's ``workflow_dispatch`` call. The repository is public, so the issue may say only the
client's code, the file id, counts and the link. Inputs are validated here (a dispatch can be
sent by anyone with write access to the repo's Actions), and the due date is three business
days (Monday to Friday) after the day the workflow runs.

    python scripts/followup_due.py          # reads INPUT_* from the environment, prints JSON
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, timedelta
from typing import Any

BUSINESS_DAYS = 3
_CODE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_COUNT = re.compile(r"^[0-9]{1,9}$")
_LINK = re.compile(r"^https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?/ui/[a-z]+\?file=[0-9a-f-]{36}$")
FIELDS = ("client_code", "file_id", "failed_blockers", "failed_warnings", "failed_rows", "link")


class BadInput(ValueError):
    """An input isn't the shape the claims app sends."""


def business_days_after(start: date, days: int = BUSINESS_DAYS) -> date:
    """``start`` plus ``days`` working days (Saturdays and Sundays don't count; no holidays)."""
    current = start
    remaining = days
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def clean(inputs: dict[str, str]) -> dict[str, str]:
    """Only the six known fields, each in its exact shape; anything else is refused."""
    unknown = set(inputs) - set(FIELDS)
    missing = set(FIELDS) - set(inputs)
    if unknown or missing:
        raise BadInput(f"inputs must be exactly {', '.join(FIELDS)}")
    checks = {"client_code": _CODE, "file_id": _UUID, "failed_blockers": _COUNT,
              "failed_warnings": _COUNT, "failed_rows": _COUNT, "link": _LINK}  # fmt: skip
    for name, pattern in checks.items():
        if not pattern.fullmatch(
            inputs[name]
        ):  # fullmatch: "$" would let a trailing newline through
            raise BadInput(f"input {name} isn't in the expected form")
    return dict(inputs)


def build_issue(inputs: dict[str, str], today: date) -> dict[str, Any]:
    """The issue's title, body and due date: client code, file id, counts and the link."""
    data = clean(inputs)
    due = business_days_after(today)
    title = f"Follow up with {data['client_code']}: issue letter sent"
    body = (
        f"An issue letter was sent for client **{data['client_code']}** "
        f"(file `{data['file_id']}`).\n\n"
        f"- Blocking rules failed: {data['failed_blockers']}\n"
        f"- Warning rules failed: {data['failed_warnings']}\n"
        f"- Rows affected: {data['failed_rows']}\n"
        f"- Open the file: {data['link']}\n\n"
        f"**Due: {due.isoformat()}** ({BUSINESS_DAYS} business days): check whether the "
        "client has sent a corrected file.\n"
    )
    return {"title": title, "body": body, "due": due.isoformat()}


def main() -> int:
    inputs = {name: os.environ.get(f"INPUT_{name.upper()}", "") for name in FIELDS}
    try:
        issue = build_issue(inputs, date.today())
    except BadInput as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(issue))
    return 0


if __name__ == "__main__":
    sys.exit(main())
