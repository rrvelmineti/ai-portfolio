"""The recurring exception, finished from the screens (ADR 0022): suggestions only for what
changed, carried columns shown as carried, and the file moving on once the changed column is
settled, without a decision on columns the approved mapping left out of the layout."""

from __future__ import annotations

from claims_onboarding.models import (
    ClaimsFile,
    ColumnMapping,
    FileStatus,
    MappingRun,
    RecurringCheck,
)
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .conftest import PASSWORD
from .test_smoke_story import walk_app  # noqa: F401 - the seeded app fixture

__all__ = ["walk_app"]


def _login(c: TestClient, name: str) -> dict[str, str]:
    r = c.post("/auth/login", data={"username": f"demo/{name}", "password": PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _seeded_like_the_hosted_demo(session: Session) -> ClaimsFile:
    """The hosted story is seeded with no model: no suggestion run, the new column unmapped."""
    file = session.scalar(
        select(ClaimsFile).join(RecurringCheck, RecurringCheck.file_id == ClaimsFile.id)
        .where(RecurringCheck.outcome == "exception"))  # fmt: skip
    assert file is not None
    session.execute(delete(MappingRun).where(MappingRun.file_id == file.id))
    session.execute(delete(ColumnMapping).where(ColumnMapping.file_id == file.id,
                                                ColumnMapping.status != "approved"))  # fmt: skip
    file.status = FileStatus.MASKED
    session.commit()
    return file


def test_the_exception_reports_the_columns_outside_the_layout(walk_app: TestClient) -> None:  # noqa: F811
    item = walk_app.get("/recurring/exceptions", headers=_login(walk_app, "demo-viewer")).json()[
        "exceptions"][0]  # fmt: skip
    # 17 columns: 13 carried, 1 changed, and 3 unchanged ones the approved mapping left unmapped
    assert (item["columns"], item["carried"], item["changed"], item["not_in_layout"]) == (
        17, 13, 1, 3)  # fmt: skip


def test_suggest_only_for_the_changed_column_and_finish_by_deciding_it(
    walk_app: TestClient,
    session: Session,  # noqa: F811
) -> None:
    file = _seeded_like_the_hosted_demo(session)
    analyst = _login(walk_app, "demo-analyst")
    before = walk_app.get(f"/files/{file.id}", headers=analyst).json()
    approved_before = {m["file_column_id"] for m in before["mappings"] if m["status"] == "approved"}
    # the suggestions view works before any run, and shows the carried columns as carried
    view = walk_app.get(f"/files/{file.id}/suggestions", headers=analyst)
    assert view.status_code == 200 and view.json()["run"] is None
    carried = [c for c in view.json()["columns"] if c["carried_from_version"] is not None]
    assert len(carried) == len(approved_before) == 13

    # suggesting is allowed (it used to 409 on a carried column) and touches only the new column
    r = walk_app.post(f"/files/{file.id}/suggestions", headers=analyst, json={})
    assert r.status_code == 201, r.text
    after = walk_app.get(f"/files/{file.id}", headers=analyst).json()
    new = [m for m in after["mappings"] if m["file_column_id"] not in approved_before]
    assert len(new) <= 1  # one changed column: one suggestion at most
    assert {m["file_column_id"] for m in after["mappings"] if m["status"] == "approved"} \
        >= approved_before  # fmt: skip

    # settle the changed column: the file moves to review although 3 columns have no mapping
    changed = next(c for c in after["columns"] if c["id"] not in approved_before
                   and c["header"] == "Network Tier")  # fmt: skip
    pending = [
        m for m in new if m["file_column_id"] == changed["id"] and m["status"] == "suggested"
    ]
    if pending:
        decided = walk_app.post(
            f"/mappings/{pending[0]['id']}/decision", headers=analyst, json={"approve": True}
        )
    else:  # the model/heuristics abstained: map it by hand
        made = walk_app.post(
            f"/files/{file.id}/mappings",
            headers=analyst,
            json={"file_column_id": changed["id"], "target_field": "unmapped"},
        )
        assert made.status_code == 201, made.text
        decided = walk_app.post(
            f"/mappings/{made.json()['id']}/decision", headers=analyst, json={"approve": True}
        )
    assert decided.status_code == 200, decided.text
    status = walk_app.get(f"/files/{file.id}", headers=analyst).json()["status"]
    assert status == "under_review"


def test_suggestions_are_made_once_then_the_file_has_moved_on(
    walk_app: TestClient,
    session: Session,  # noqa: F811
) -> None:
    file = _seeded_like_the_hosted_demo(session)
    analyst = _login(walk_app, "demo-analyst")
    first = walk_app.post(f"/files/{file.id}/suggestions", headers=analyst, json={})
    assert first.status_code == 201
    again = walk_app.post(f"/files/{file.id}/suggestions", headers=analyst, json={})
    assert again.status_code == 409 and "masked file" in again.json()["detail"]
