"""Try a point-in-time restore on Neon and record what works (QA, ADR 0027).

    NEON_API_KEY=... NEON_PROJECT_ID=... DATABASE_URL=<owner url of the source branch> \
        uv run python scripts/neon_restore_check.py [--minutes-ago 30] [--summary FILE]

Steps, each reported with what it found (a step that cannot be done on the plan is a *finding*,
not a crash; the report says what to do instead):

1. read the project: plan limits, and how much history is kept (``history_retention_seconds``);
2. create a branch at a past timestamp from the default branch (a point-in-time restore);
3. connect to it and compare row counts with the source, then verify the audit hash chain there;
4. delete the branch.

The restored branch is a copy for inspection; it is never promoted. Needs the Neon API key and the
project id (repository secret and variable) and the source database URL; it only reads the source.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

API = "https://console.neon.tech/api/v2"
COUNT_SQL = {
    "auth.tenants": "SELECT count(*) FROM auth.tenants",
    "auth.users": "SELECT count(*) FROM auth.users",
    "auth.audit_log": "SELECT count(*) FROM auth.audit_log",
}


class Neon:
    def __init__(self, key: str, project: str) -> None:
        self.key, self.project = key, project

    def call(self, method: str, path: str, body: Any = None) -> Any:  # noqa: ANN401 - JSON
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - the fixed https API
            f"{API}{path}", data=data, method=method,
            headers={"Authorization": f"Bearer {self.key}", "Accept": "application/json",
                     "Content-Type": "application/json"})  # fmt: skip
        try:
            with urllib.request.urlopen(request, timeout=60) as r:  # noqa: S310
                raw = r.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise NeonError(f"HTTP {exc.code} {detail}") from None
        return json.loads(raw) if raw else None

    def wait_for(self, operations: list[dict[str, Any]], seconds: int = 180) -> None:
        deadline = time.time() + seconds
        for op in operations:
            while time.time() < deadline:
                got = self.call("GET", f"/projects/{self.project}/operations/{op['id']}")
                if got["operation"]["status"] in ("finished", "skipped"):
                    break
                if got["operation"]["status"] in ("failed", "cancelled"):
                    raise NeonError(f"operation {op['action']} {got['operation']['status']}")
                time.sleep(2)


class NeonError(RuntimeError):
    pass


def connect(url: str) -> psycopg.Connection[Any]:
    """Connect, waiting for a freshly created branch's compute to start."""
    last: Exception | None = None
    for _ in range(6):
        try:
            return psycopg.connect(url, connect_timeout=30)
        except psycopg.OperationalError as exc:
            last = exc
            time.sleep(5)
    raise NeonError(f"could not connect to the restored branch: {last}")


def connection_uri(neon: Neon, branch_id: str, created: dict[str, Any]) -> str | None:
    """A connection string for the new branch: from the create response if it carries one, else
    from the API (the branch's database and a non-protected role)."""
    uris = created.get("connection_uris") or []
    if uris:
        return str(uris[0]["connection_uri"])
    base = f"/projects/{neon.project}/branches/{branch_id}"
    databases = neon.call("GET", f"{base}/databases")["databases"]
    roles = neon.call("GET", f"{base}/roles")["roles"]
    role = next((r for r in roles if not r.get("protected")), roles[0])
    query = (f"branch_id={branch_id}&database_name={databases[0]['name']}"
             f"&role_name={role['name']}")  # fmt: skip
    got = neon.call("GET", f"/projects/{neon.project}/connection_uri?{query}")
    return str(got["uri"]) if got and got.get("uri") else None


def counts(url: str) -> dict[str, int]:
    out: dict[str, int] = {}
    with connect(url) as conn, conn.cursor() as cur:
        for name, sql in COUNT_SQL.items():
            cur.execute(sql)  # fixed statements above
            row = cur.fetchone()
            out[name] = int(row[0]) if row else -1
    return out


def chain_ok(url: str) -> tuple[bool, str]:
    with connect(url) as conn, conn.cursor() as cur:
        try:
            cur.execute("SELECT out_chain, out_ok, out_checked, out_problem "
                        "FROM auth.verify_audit_chain()")  # fmt: skip
        except psycopg.errors.UndefinedFunction:
            return True, "the restored point predates the audit-chain migration: nothing to verify"
        rows = cur.fetchall()
    bad = [r for r in rows if not r[1]]
    total = sum(int(r[2]) for r in rows)
    return (not bad, f"{len(rows)} chains, {total} rows" + (f", broken: {bad}" if bad else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--minutes-ago", type=int, default=30)
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    key, project = os.environ.get("NEON_API_KEY"), os.environ.get("NEON_PROJECT_ID")
    source = os.environ.get("DATABASE_URL")
    if not (key and project):
        print("SKIPPED: NEON_API_KEY and NEON_PROJECT_ID are not set")  # noqa: T201
        return 0
    neon = Neon(key, project)
    lines = [f"## Neon restore check, {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}", ""]
    failed = False

    def note(step: str, text: str, ok: bool | None = None) -> None:
        nonlocal failed
        mark = "" if ok is None else ("PASS " if ok else "FINDING ")
        failed = failed or ok is False
        lines.append(f"- **{step}:** {mark}{text}")
        print(f"{step}: {mark}{text}")  # noqa: T201

    branch_id: str | None = None
    try:
        info = neon.call("GET", f"/projects/{project}")["project"]
        keep = info.get("history_retention_seconds")
        note(
            "project",
            f"plan region {info.get('region_id')}, history kept "
            f"{keep} s ({(keep or 0) / 3600:.1f} h): a restore can reach back that far at most",
        )
        branches = neon.call("GET", f"/projects/{project}/branches")["branches"]
        default = next(b for b in branches if b.get("default"))
        note("default branch", f"{default['name']} ({default['id']}); "
             f"{len(branches)} branch(es) now")  # fmt: skip
        when = (datetime.now(UTC) - timedelta(minutes=args.minutes_ago)).replace(microsecond=0)
        if keep is not None and args.minutes_ago * 60 > keep:
            note(
                "timestamp",
                f"{args.minutes_ago} min is beyond the {keep} s window: "
                "a point-in-time restore that old is not possible on this plan",
                False,
            )
            raise NeonError("outside the history window")
        name = f"restore-check-{when.strftime('%Y%m%d%H%M%S')}"
        created = neon.call("POST", f"/projects/{project}/branches", {
            "endpoints": [{"type": "read_write"}],
            "branch": {"name": name, "parent_id": default["id"],
                       "parent_timestamp": when.isoformat().replace("+00:00", "Z")}})  # fmt: skip
        branch_id = created["branch"]["id"]
        neon.wait_for(created.get("operations", []))
        note(
            "restore to a branch",
            f"branch {name} created from {default['name']} as it was at "
            f"{when.isoformat()} ({args.minutes_ago} min ago)",
            True,
        )
        restored = connection_uri(neon, branch_id, created)
        if not restored:
            note("connect", "no connection string could be obtained for the new branch", False)
            raise NeonError("no connection uri")
        before = counts(restored)
        note("restored data", f"row counts at that time: {before}", True)
        if source:
            now = counts(source)
            grew = {k: now[k] - before[k] for k in now}
            note("compared with now", f"source now {now}; change since then {grew} (a restore "
                 "is a past state, so differences are expected, never negative)",
                 all(v >= 0 for v in grew.values()))  # fmt: skip
        ok, detail = chain_ok(restored)
        note("audit chain on the restored copy", detail, ok)
    except (NeonError, StopIteration, KeyError, psycopg.Error) as exc:
        note("stopped", f"{type(exc).__name__}: {str(exc)[:300]}", False)
    finally:
        if branch_id:
            try:
                neon.call("DELETE", f"/projects/{project}/branches/{branch_id}")
                note("clean up", "the restore branch was deleted")
            except NeonError as exc:
                note("clean up", f"could not delete the branch {branch_id}: {exc}", False)
    text = "\n".join(lines) + "\n"
    if args.summary:
        args.summary.write_text(text, "utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
