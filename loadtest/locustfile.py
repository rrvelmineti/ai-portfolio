"""Load scenario for the claims app (QA, ADR 0027): signed-in analysts reading the screens and the
data behind them, with an occasional upload.

Run by ``scripts/run_loadtest.py`` against a local stack (never the free live host):

    uv run locust -f loadtest/locustfile.py --headless -u 20 -r 2 -t 10m --host http://127.0.0.1:8081

Environment: ``LOAD_USER`` (``tenant/user``), ``LOAD_PASSWORD``; optional ``LOAD_RESULTS`` (a JSON
file for the summary). The run **fails** (exit code 1) unless there are zero errors and the p95 of
all reads is under ``LOAD_READ_P95_MS`` (default 1000).
"""

from __future__ import annotations

import json
import os
import random
import uuid
from typing import Any

from locust import HttpUser, between, events, task
from locust.env import Environment

READ_P95_MS = float(os.environ.get("LOAD_READ_P95_MS", "1000"))
SCREENS = (
    "/ui",
    "/ui/clients",
    "/ui/intake",
    "/ui/privacy",
    "/ui/mapping",
    "/ui/rules",
    "/ui/signoff",
    "/ui/exceptions",
    "/ui/metrics",
    "/ui/profiles",
    "/ui/static/app.js",
)
API_READS = ("/files", "/clients", "/auth/me", "/rules", "/summary", "/usage/ai",
             "/recurring/exceptions", "/ui/summary")  # fmt: skip
PER_FILE = ("intake", "privacy-report", "suggestions", "rule-results")


class Analyst(HttpUser):
    wait_time = between(1.0, 3.0)  # a person reading a screen between clicks

    def on_start(self) -> None:
        self.token: str | None = None
        self.files: list[dict[str, Any]] = []
        self.clients: list[dict[str, Any]] = []
        self.login()
        self.refresh_lists()

    def login(self) -> None:
        with self.client.post(
            "/auth/login",
            name="login",
            data={"username": os.environ["LOAD_USER"], "password": os.environ["LOAD_PASSWORD"]},
            catch_response=True,
        ) as r:
            if r.status_code != 200:
                r.failure(f"login {r.status_code}")
                return
            self.token = r.json()["access_token"]

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def refresh_lists(self) -> None:
        self.files = self.get("/files", "setup") or []
        self.clients = self.get("/clients", "setup") or []

    def get(self, path: str, name: str) -> Any:  # noqa: ANN401 - JSON
        with self.client.get(path, headers=self.headers, name=name, catch_response=True) as r:
            if r.status_code == 401:  # the 15-minute token ran out: sign in again, once
                self.login()
                r.failure("401 (token expired)")
                return None
            if r.status_code != 200:
                r.failure(f"{r.status_code}")
                return None
            try:
                return r.json()
            except ValueError:
                return None  # a page, not JSON

    @task(6)
    def screen(self) -> None:
        path = random.choice(SCREENS)  # noqa: S311 - a load mix, not security
        with self.client.get(path, name=f"read screen {path}", catch_response=True) as r:
            if r.status_code != 200 or "content-security-policy" not in r.headers:
                r.failure(f"{r.status_code}")

    @task(5)
    def api_read(self) -> None:
        path = random.choice(API_READS)  # noqa: S311
        self.get(path, f"read api {path}")

    @task(5)
    def file_read(self) -> None:
        if not self.files:
            return
        f = random.choice(self.files)  # noqa: S311
        kind = random.choice(PER_FILE)  # noqa: S311
        with self.client.get(f"/files/{f['id']}/{kind}", headers=self.headers,
                             name=f"read file {kind}", catch_response=True) as r:  # fmt: skip
            if r.status_code in (200, 404):  # a file may not have that step yet: not an error
                r.success()
            else:
                r.failure(f"{r.status_code}")

    @task(1)
    def upload(self) -> None:
        if not self.clients:
            return
        client = random.choice(self.clients)  # noqa: S311
        rows = "\n".join(
            f"CL-{uuid.uuid4().hex[:10]},Member {i},{random.randint(10, 999)}.00"  # noqa: S311
            for i in range(25)
        )
        body = f"Claim ID,Member Name,Billed Amount\n{rows}\n".encode()
        with self.client.post(
            f"/clients/{client['id']}/files",
            headers=self.headers,
            name="upload",
            files={"file": (f"load-{uuid.uuid4().hex[:8]}.csv", body, "text/csv")},
            catch_response=True,
        ) as r:
            if r.status_code != 201:
                r.failure(f"upload {r.status_code}")


def _percentile(times: dict[int, int], q: float) -> float:
    total = sum(times.values())
    if not total:
        return 0.0
    seen = 0
    for ms in sorted(times):
        seen += times[ms]
        if seen >= q * total:
            return float(ms)
    return float(max(times))


@events.quitting.add_listener
def judge(environment: Environment, **_kw: Any) -> None:  # noqa: ANN401
    """Zero errors and a read p95 under the target, or the run fails."""
    entries = environment.stats.entries
    reads: dict[int, int] = {}
    read_count = 0
    for (name, _method), entry in entries.items():
        if name.startswith("read "):
            read_count += entry.num_requests
            for ms, n in entry.response_times.items():
                reads[ms] = reads.get(ms, 0) + n
    total = environment.stats.total
    upload = next((e for (n, _m), e in entries.items() if n == "upload"), None)
    summary = {
        "requests": total.num_requests,
        "failures": total.num_failures,
        "reads": read_count,
        "read_p50_ms": _percentile(reads, 0.5),
        "read_p95_ms": _percentile(reads, 0.95),
        "read_p99_ms": _percentile(reads, 0.99),
        "uploads": upload.num_requests if upload else 0,
        "upload_p95_ms": upload.get_response_time_percentile(0.95) if upload else 0,
        "rps": round(total.total_rps, 1),
        "target_read_p95_ms": READ_P95_MS,
        "failure_names": sorted({e.name for e in entries.values() if e.num_failures}),
    }
    if path := os.environ.get("LOAD_RESULTS"):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
    if total.num_failures or summary["read_p95_ms"] >= READ_P95_MS:
        environment.process_exit_code = 1
