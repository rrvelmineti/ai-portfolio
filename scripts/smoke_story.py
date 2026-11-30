"""Walk the demo story on a running instance and say whether every step works.

    uv run python scripts/smoke_story.py --base-url https://claims-onboarding-demo.onrender.com
    uv run python scripts/smoke_story.py --base-url http://127.0.0.1:8099 --full

Read-only by default: sign in as the guest viewer and check that the seeded story is all
there (a new client waiting for AI mapping, an issue letter, a file ready for sign-off, a clean
recurring file accepted by the system, a recurring exception waiting), that the metrics page
has live numbers and the committed results, and that the sample files download.

``--full`` also walks the write steps as the guest analyst and guest manager (new client,
upload and masking, a resubmission and its comparison, sign-off to live, approving a new column
and accepting the exception, a recurring file auto-accepted). It changes the demo's data, so
run ``scripts/seed_walkthrough.py --reset`` afterwards (the workflow does).

Guest logins come from the instance's own sign-in card (``/ui/guests``), so no secret is needed.
Standard library only; nothing sensitive is printed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

WAKE_SECONDS = 240  # a sleeping free-plan host takes about a minute to wake


class Fail(Exception):
    """A step didn't hold."""


class Session:
    """One signed-in guest."""

    def __init__(self, base: str, username: str, password: str) -> None:
        self.base, self.token = base, ""
        status, body = self.raw("POST", "/auth/login", form={"username": username,
                                                             "password": password})  # fmt: skip
        if status != 200:
            raise Fail(f"{username} couldn't sign in (HTTP {status})")
        self.token = json.loads(body)["access_token"]

    def raw(self, method: str, path: str, *, json_body: Any = None,  # noqa: ANN401
            form: dict[str, str] | None = None, multipart: tuple[str, str, bytes, dict[str, str]]
            | None = None) -> tuple[int, bytes]:  # fmt: skip
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        data: bytes | None = None
        if json_body is not None:
            data, headers["Content-Type"] = json.dumps(json_body).encode(), "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif multipart is not None:
            field, filename, content, extra = multipart
            boundary = uuid.uuid4().hex
            parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                     for k, v in extra.items()]  # fmt: skip
            head = (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'
            )
            data = ("".join(parts) + head).encode() + content + f"\r\n--{boundary}--\r\n".encode()
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 - the given URL
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def call(
        self,
        method: str,
        path: str,
        *,
        ok: tuple[int, ...] = (200, 201),
        **kwargs: Any,  # noqa: ANN401
    ) -> Any:  # noqa: ANN401
        status, body = self.raw(method, path, **kwargs)
        if status not in ok:
            raise Fail(
                f"{method} {path} answered HTTP {status}: {body[:200].decode('utf-8', 'replace')}"
            )
        try:
            return json.loads(body)
        except ValueError:
            return body


class Walk:
    def __init__(self) -> None:
        self.failed = 0

    def step(self, name: str, fn: Callable[[], str | None]) -> bool:
        try:
            note = fn()
        except (Fail, KeyError, IndexError, ValueError, urllib.error.URLError) as exc:
            self.failed += 1
            print(f"FAIL  {name}: {exc}")
            return False
        print(f"ok    {name}" + (f" ({note})" if note else ""))
        return True


def wait_ready(base: str) -> None:
    deadline = time.monotonic() + WAKE_SECONDS
    while True:
        try:
            with urllib.request.urlopen(base + "/readyz", timeout=30) as resp:  # noqa: S310
                if resp.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError):
            pass
        if time.monotonic() > deadline:
            raise Fail(f"{base} didn't become ready within {WAKE_SECONDS}s")
        time.sleep(5)


def read_only(base: str, walk: Walk, guests: dict[str, str]) -> None:
    viewer = Session(base, f"demo/demo-viewer", guests["demo/demo-viewer"])  # noqa: F541
    files: list[dict[str, Any]] = []

    def story() -> str:
        nonlocal files
        files = viewer.call("GET", "/files")
        have = sorted(f["status"] for f in files)
        for status in ("masked", "issues_sent", "ready_for_signoff", "live", "accepted"):
            if status not in have:
                raise Fail(f"no file at {status}: {have}")
        return f"{len(files)} files"

    walk.step("the seeded story is there (new client, letter, sign-off, recurring)", story)

    def recurring() -> str:
        waiting = viewer.call("GET", "/recurring/exceptions")["count"]
        auto = viewer.call("GET", "/recurring/auto-accepted")["count"]
        if waiting < 1 or auto < 1:
            raise Fail(f"{waiting} waiting, {auto} auto-accepted")
        return f"{waiting} exception waiting, {auto} auto-accepted"

    walk.step("recurring: one clean file auto-accepted, one exception waiting", recurring)

    def stats() -> str:
        body = viewer.call("GET", "/stats")
        if body["live"]["files"]["processed"] < 7 or len(body["evaluation"]) < 8:
            raise Fail("the metrics have too little in them")
        return f"{body['live']['files']['processed']} files, {len(body['evaluation'])} results"

    walk.step("metrics: live counts and committed results", stats)

    def summary() -> str:
        s = viewer.call("GET", "/summary")
        if not s.get("mapping") or not s.get("rules_agreement"):
            raise Fail("the home screen has no results")
        return f"profile {s['profile']}, commit {(s.get('commit') or 'n/a')[:7]}"

    walk.step("home screen numbers", summary)

    def samples() -> str:
        listed = viewer.call("GET", "/samples")
        for sample in listed:
            status, body = viewer.raw("GET", f"/samples/{sample['name']}")
            if status != 200 or len(body) < 1000:
                raise Fail(f"{sample['name']}: HTTP {status}, {len(body)} bytes")
        return f"{len(listed)} sample files"

    walk.step("sample files download", samples)

    def pages() -> str:
        for path in ("/ui", "/ui/intake", "/ui/exceptions", "/ui/metrics"):
            status, _ = viewer.raw("GET", path)
            if status != 200:
                raise Fail(f"{path} answered HTTP {status}")
        return "4 pages"

    walk.step("screens load", pages)


def full(base: str, walk: Walk, guests: dict[str, str]) -> None:  # noqa: C901, PLR0915
    if "demo/demo-manager" not in guests:
        walk.step("a manager guest is on the sign-in card", lambda: _raise("no demo-manager guest"))
        return
    analyst = Session(base, "demo/demo-analyst", guests["demo/demo-analyst"])
    manager = Session(base, "demo/demo-manager", guests["demo/demo-manager"])
    clients = {c["code"]: c for c in analyst.call("GET", "/clients")}
    state: dict[str, Any] = {}

    def sample(name: str) -> bytes:
        status, body = analyst.raw("GET", f"/samples/{name}")
        if status != 200:
            raise Fail(f"sample {name}: HTTP {status}")
        return body

    def upload(client_id: str, filename: str, data: bytes, **extra: str) -> dict[str, Any]:
        report: dict[str, Any] = analyst.call(
            "POST", f"/clients/{client_id}/files", multipart=("file", filename, data, extra)
        )
        return report

    def new_client() -> str:
        client = clients.get("OKB") or analyst.call(
            "POST", "/clients", json_body={"code": "OKB", "name": "Oakmont Benefits Administration"}
        )
        report = upload(client["id"], "okb-week1.txt", sample("okb-week1"))
        state["okb"] = report["file_id"]
        analyst.call("GET", f"/files/{state['okb']}/privacy-report")
        analyst.call("POST", f"/files/{state['okb']}/transitions", json_body={"to": "masked"})
        return "uploaded, masked, privacy report read"

    walk.step("new client: upload, masking, privacy report", new_client)

    def ai_mapping() -> str:
        status, body = analyst.raw(
            "POST",
            f"/files/{state['okb']}/suggestions",
            json_body={"alias": "gemini-35-flash-lite"},
        )
        if status == 201:
            return "AI suggestions made"
        if status == 429:  # the demo's usage caps are on: a refusal is the caps working
            return "usage cap reached (caps are on)"
        raise Fail(f"suggestions answered HTTP {status}: {body[:200].decode('utf-8', 'replace')}")

    walk.step("new client: AI mapping suggestions (or the cap)", ai_mapping)

    def resubmission() -> str:
        issues = next(f for f in analyst.call("GET", "/files") if f["status"] == "issues_sent")
        report = upload(issues["client_id"], "cvh-week1-corrected.txt",
                        sample("cvh-week1-corrected"), previous_file_id=issues["id"])  # fmt: skip
        state["resub"] = report["file_id"]
        return "resubmission accepted at intake"

    walk.step("issue letter route: resubmission uploaded", resubmission)

    def signoff() -> str:
        ready = next(f for f in analyst.call("GET", "/files") if f["status"] == "ready_for_signoff")
        manager.call("POST", f"/files/{ready['id']}/signoff", json_body={"approve": True})
        after = manager.call("GET", f"/files/{ready['id']}")
        if after["status"] != "live":
            raise Fail(f"after sign-off the file is {after['status']}")
        return "live"

    walk.step("sign-off by the guest manager: live", signoff)

    def accept_exception() -> str:
        item = analyst.call("GET", "/recurring/exceptions")["exceptions"][0]
        fid = item["file_id"]
        view = analyst.call("GET", f"/files/{fid}/suggestions")
        decisions = []
        for col in view["columns"]:
            mapping = col.get("mapping")  # carried columns are already approved: leave them
            if mapping is None:
                decisions.append({"file_column_id": col["file_column_id"], "action": "edit",
                                  "target": "unmapped"})  # fmt: skip
            elif mapping.get("status") == "suggested":
                decisions.append({"file_column_id": col["file_column_id"], "action": "approve"})
        if decisions:
            analyst.call("POST", f"/files/{fid}/mapping-decisions",
                         json_body={"decisions": decisions})  # fmt: skip
        if view["file_status"] in ("mapped",):
            analyst.call("POST", f"/files/{fid}/transitions", json_body={"to": "under_review"})
        analyst.call("POST", f"/files/{fid}/rules/run")
        done = manager.call(
            "POST",
            f"/files/{fid}/accept",
            json_body={"note": "Checked the new column and the counts."},
        )
        if done["status"] != "accepted":
            raise Fail(f"after accepting, the file is {done['status']}")
        return "approved by the analyst, accepted by the manager"

    walk.step("recurring exception: analyst approves, manager accepts", accept_exception)

    def auto_accept() -> str:
        bwb = clients["BWB"]
        report = upload(bwb["id"], "bwb-week5.csv", sample("bwb-week5"))
        file = analyst.call("GET", f"/files/{report['file_id']}")
        check = analyst.call("GET", f"/files/{report['file_id']}/recurring")
        if file["status"] != "accepted" or check["outcome"] != "auto_accepted":
            raise Fail(f"{file['status']} / {check['outcome']}")
        return "the near-limit file was accepted by the system"

    walk.step("recurring: a clean file is auto-accepted with no person", auto_accept)


def _raise(message: str) -> str:
    raise Fail(message)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--full", action="store_true", help="also walk the write steps")
    args = parser.parse_args(argv)
    base = args.base_url.rstrip("/")
    walk = Walk()
    try:
        wait_ready(base)
        with urllib.request.urlopen(base + "/ui/guests", timeout=30) as resp:  # noqa: S310
            guests = {g["username"]: g["password"] for g in json.load(resp)}
    except (Fail, urllib.error.URLError) as exc:
        print(f"FAIL  {base} isn't reachable: {exc}")
        return 1
    print(f"ok    {base} is up; guests on the sign-in card: {', '.join(sorted(guests))}")
    try:
        read_only(base, walk, guests)
        if args.full:
            full(base, walk, guests)
    except Fail as exc:
        print(f"FAIL  {exc}")
        return 1
    print(f"{'FAILED' if walk.failed else 'PASSED'}: {walk.failed} failing step(s)")
    return 1 if walk.failed else 0


if __name__ == "__main__":
    sys.exit(main())
