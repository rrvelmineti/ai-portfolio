"""Contract tests: the response shapes the screens consume are frozen (QA, ADR 0026).

``tests/contracts/*.json`` hold a shape per endpoint (files, intake and upload, suggestions,
rule results, rules, letter, exceptions, usage, and the few the shell needs). Real responses from
the seeded demo story are checked against them, so an API change that drops a field or changes a
type fails here, with the path of the problem, instead of silently breaking a screen.

Also checked: every key in a contract is still read by some screen, every API path a screen calls
has a contract (or is listed as covered elsewhere), and the shapes keep their request in one place.

Regenerate a contract deliberately with ``UPDATE_CONTRACTS=1`` and review the diff: it is a
change to what the screens may rely on.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from ai_platform_demo.usage import metadata
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text

from . import contract_helpers as ch
from .test_demo_story import _login, demo, http  # noqa: F401 - the seeded story and its login

__all__ = ["demo", "http"]
UPDATE = os.environ.get("UPDATE_CONTRACTS") == "1"

# name -> (method, path template); {file} = a file in the state the screen shows, {client} = client
CONTRACTS: dict[str, tuple[str, str]] = {
    "files": ("GET", "/files"),
    "clients": ("GET", "/clients"),
    "me": ("GET", "/auth/me"),
    "intake": ("GET", "/files/{any}/intake"),
    "privacy_report": ("GET", "/files/{masked}/privacy-report"),
    "suggestions": ("GET", "/files/{mapped}/suggestions"),
    "rule_results": ("GET", "/files/{ruled}/rule-results"),
    "rules": ("GET", "/rules"),
    "letter": ("GET", "/files/{letter}/letter"),
    "exceptions": ("GET", "/recurring/exceptions"),
    "usage": ("GET", "/usage/ai"),
    "upload_rejected": ("POST", "/clients/{client}/files"),
}
# API paths the screens call that are not contracts of their own (actions, downloads, or covered
# by the contracts above); every other path a screen calls must have a contract.
NOT_A_CONTRACT = {
    "/files/{id}/rules/run", "/files/{id}/rules/preview", "/files/{id}/rule-suggestions",
    "/files/{id}/signoff", "/files/{id}/accept", "/files/{id}/parse-overrides",
    "/files/{id}/letter/approve", "/files/{id}/letter.pdf", "/files/{id}/letter.html",
    "/files/{id}/comparison", "/files/{id}/recurring", "/rules/{id}/decision",
    "/sources/{id}", "/sources", "/samples", "/stats", "/summary", "/assistant/ask",
    "/assistant/example", "/recurring/auto-accepted", "/clients/{id}", "/auth/renew",
    "/files/{id}", "/files/{id}/suggestions", "/files/{id}/privacy-report",
}  # fmt: skip


def _pick(files: list[dict[str, Any]], *statuses: str) -> str:
    return str(next(f["id"] for f in files if f["status"] in statuses))


def _resolve(c: TestClient, h: dict[str, str], template: str) -> str:
    files = c.get("/files", headers=h).json()
    ids = {
        "any": files[0]["id"],
        "masked": _pick(
            files, "masked", "mapped", "under_review", "issues_sent", "ready_for_signoff"
        ),
        "mapped": _pick(files, "mapped", "under_review", "issues_sent", "ready_for_signoff"),
        "ruled": _pick(files, "issues_sent", "ready_for_signoff", "rules_run"),
        "letter": _pick(files, "issues_sent"),
        "client": c.get("/clients", headers=h).json()[0]["id"],
    }
    return template.format(**ids)


def _response(c: TestClient, h: dict[str, str], name: str) -> Any:  # noqa: ANN401
    method, template = CONTRACTS[name]
    path = _resolve(c, h, template)
    if method == "POST":  # a zero-byte upload: what the screens show a rejected file with
        r = c.post(path, headers=h, files={"file": ("empty.csv", b"", "text/csv")})
        assert r.status_code == 422, r.text
    else:
        r = c.get(path, headers=h)
        assert r.status_code == 200, f"{name}: {r.status_code} {r.text[:200]}"
    return r.json()


@pytest.fixture
def demo_tables(connection: Connection) -> Any:  # noqa: ANN401
    connection.execute(text('CREATE SCHEMA IF NOT EXISTS "demo"'))
    metadata.create_all(connection, checkfirst=True)


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_the_response_matches_its_contract(http: TestClient, name: str) -> None:  # noqa: F811
    h = _login(http, "demo-analyst")
    body = _response(http, h, name)
    if UPDATE:
        shape = ch.infer(body, ch.screens_text())
        method, path = CONTRACTS[name]
        (ch.CONTRACTS / f"{name}.json").write_text(
            json.dumps({"request": f"{method} {path}", "shape": shape}, indent=2) + "\n", "utf-8"
        )
        return
    contract = ch.load(name)
    assert contract["request"] == " ".join(CONTRACTS[name])
    # usage: with the caps off the answer is just {"enabled": false} (the caps-on shape is
    # checked in its own test below)
    shape = (
        {"enabled": "bool"} if name == "usage" and not body.get("enabled") else contract["shape"]
    )
    problems = ch.check(body, shape)
    assert problems == [], (
        f"{name}: the API no longer matches what the screens read:\n" + "\n".join(problems)
    )


def test_usage_is_the_same_shape_with_the_caps_on_and_off(
    http: TestClient,
    demo_tables: Any,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN401, F811
) -> None:
    h = _login(http, "demo-analyst")
    off = http.get("/usage/ai", headers=h).json()
    assert off == {"enabled": False}
    monkeypatch.setenv("DEMO_AI_CAPS", "true")
    on = http.get("/usage/ai", headers=h).json()
    assert on["enabled"] is True
    if UPDATE:
        shape = ch.infer(on, ch.screens_text())
        (ch.CONTRACTS / "usage.json").write_text(
            json.dumps({"request": "GET /usage/ai", "shape": shape}, indent=2) + "\n", "utf-8"
        )
        return
    shape = ch.load("usage")["shape"]
    assert ch.check(on, shape) == [], "usage (caps on)"
    assert ch.check(off, {"enabled": "bool"}) == []


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_every_key_in_a_contract_is_still_read_by_a_screen(name: str) -> None:
    if UPDATE:
        return
    text_ = ch.screens_text()
    stale = [k for k in set(ch.spec_keys(ch.load(name)["shape"])) if not ch.consumed(k, text_)]
    assert stale == [], f"{name}: no screen reads {stale} any more: remove it from the contract"


def test_every_api_path_a_screen_calls_has_a_contract() -> None:
    called = ch.used_api_paths(ch.screens_text())
    covered = {template.replace("{any}", "{id}").replace("{masked}", "{id}")
               .replace("{mapped}", "{id}").replace("{ruled}", "{id}")
               .replace("{letter}", "{id}").replace("{client}", "{id}")
               for _, template in CONTRACTS.values()} | NOT_A_CONTRACT  # fmt: skip
    missing = sorted(p for p in called if p not in covered)
    assert missing == [], (
        f"a screen calls {missing} with no contract: add one in test_contracts.py "
        "(or list it in NOT_A_CONTRACT with the reason)"
    )


PER_FILE = {
    "intake": "/files/{id}/intake",
    "privacy_report": "/files/{id}/privacy-report",
    "suggestions": "/files/{id}/suggestions",
    "rule_results": "/files/{id}/rule-results",
    "letter": "/files/{id}/letter",
}


def test_every_file_of_the_story_matches_the_per_file_contracts(
    http: TestClient,  # noqa: F811
) -> None:
    """The seeded story has files at every stage, so nulls, empty lists and filled ones all meet
    the contracts: a shape that is too narrow fails here, not in a visitor's browser."""
    if UPDATE:
        return
    h = _login(http, "demo-analyst")
    files = http.get("/files", headers=h).json()
    assert len(files) >= 7
    checked = dict.fromkeys(PER_FILE, 0)
    for f in files:
        for name, template in PER_FILE.items():
            r = http.get(template.format(id=f["id"]), headers=h)
            if r.status_code != 200:  # e.g. no letter yet: the screens treat it as "none"
                continue
            checked[name] += 1
            problems = ch.check(r.json(), ch.load(name)["shape"])
            assert problems == [], f"{name} for a {f['status']} file: " + "; ".join(problems)
    assert all(n >= 1 for n in checked.values()), checked


# ----------------------------------------------- the checker itself


def test_the_checker_catches_a_dropped_field_a_changed_type_and_allows_additions() -> None:
    shape = {"id": "string", "rows": "int|null", "items": [{"name": "string"}],
             "extra?": "bool", "owner": {"|null": True, "id": "string"}}  # fmt: skip
    good = {"id": "x", "rows": None, "items": [{"name": "a", "more": 1}], "owner": None,
            "added_later": [1, 2]}  # fmt: skip
    assert ch.check(good, shape) == []  # additive changes and allowed nulls are fine
    assert ch.check({k: v for k, v in good.items() if k != "id"}, shape) == ["$.id: missing"]
    assert ch.check({**good, "rows": "12"}, shape) == ["$.rows: expected int|null, got string"]
    assert ch.check({**good, "items": [{"nom": "a"}]}, shape) == ["$.items[0].name: missing"]
    assert ch.check({**good, "owner": {"id": 3}}, shape) == ["$.owner.id: expected string, got int"]
    assert ch.check([], shape) == ["$: expected an object, got array"]


def test_a_real_response_that_loses_a_field_fails_its_contract(http: TestClient) -> None:  # noqa: F811
    h = _login(http, "demo-analyst")
    files = http.get("/files", headers=h).json()
    broken = [{k: v for k, v in f.items() if k != "status"} for f in files]
    problems = ch.check(broken, ch.load("files")["shape"])
    assert problems and problems[0] == "$[0].status: missing"
    renamed = [{**{k: v for k, v in f.items() if k != "row_count"}, "rows": f["row_count"]}
               for f in files]  # fmt: skip
    assert ch.check(renamed, ch.load("files")["shape"])[0] == "$[0].row_count: missing"
