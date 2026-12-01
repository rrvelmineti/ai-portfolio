"""Run the load test against a local stack and record the result (QA, ADR 0027).

    TEST_DATABASE_URL=postgresql+psycopg://... uv run python scripts/run_loadtest.py \
        [--users 20] [--minutes 10] [--write docs/load-test-results.md]

Builds the stack the way the demo runs: a scratch Postgres database, migrated, with the
least-privilege app role, the demo users and the walkthrough story; the claims app as a separate
uvicorn process on that database; then ``locust`` (``loadtest/locustfile.py``) drives it. Never aim
this at the live host. Exit status is locust's: 1 if there was any error or the read p95 missed.
"""

# ruff: noqa: E501, S603, T201  (an operator script: long report lines, fixed subprocess arguments)
from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ai_platform_common.context import request_context
from ai_platform_common.db import make_session_factory
from ai_platform_common.testing import temporary_database, test_database_admin_url
from ai_platform_demo.roles import app_database_url, bootstrap_app_role, migrate_all
from ai_platform_demo.seed import DEMO_USERS, seed
from claims_onboarding.db import CLAIMS_GRANTS
from claims_onboarding.db import migrate as migrate_claims
from claims_onboarding.demo_story import seed_story
from claims_onboarding.ingestion.crypto import FileKeys, HashKeys
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.storage import LocalStore
from cryptography.fernet import Fernet
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
PASSWORDS = {f"DEMO_{n}_PASSWORD": f"load-{n.lower()}-" + "x" * 12
             for n in ("ADMIN", "ANALYST", "VIEWER", "REVIEWER")}  # fmt: skip


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def hardware() -> str:
    mem = "?"
    try:
        kb = int(
            next(
                line
                for line in Path("/proc/meminfo").read_text().splitlines()
                if line.startswith("MemTotal")
            ).split()[1]
        )
        mem = f"{kb / 1024 / 1024:.1f} GB"
    except (OSError, StopIteration, ValueError):
        pass
    return f"{os.cpu_count()} CPUs, {mem} RAM, {platform.platform()}, Python {platform.python_version()}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--minutes", type=int, default=10)
    parser.add_argument("--write", type=Path)
    args = parser.parse_args(argv)
    admin_url = test_database_admin_url()
    with temporary_database(admin_url, [migrate_claims], prefix="loadtest") as url, \
            tempfile.TemporaryDirectory() as tmp:  # fmt: skip
        owner_url = (
            url.render_as_string(hide_password=False)
            if hasattr(url, "render_as_string")
            else str(url)
        )
        migrate_all(owner_url)  # auth, observability, guardrails, usage (claims already above)
        app_pw = "load-app-" + uuid.uuid4().hex
        bootstrap_app_role(owner_url, app_pw, extra_grants=CLAIMS_GRANTS)
        keys = Fernet.generate_key().decode()
        hash_key = "load-hash-" + "x" * 40
        os.environ.update(PASSWORDS)
        engine = create_engine(owner_url)
        factory = make_session_factory(engine)
        ing = Ingestion(
            store=LocalStore(Path(tmp) / "store"),
            file_keys=FileKeys.from_env({"CLAIMS_FILE_KEYS": keys}),
            hash_keys=HashKeys.from_env({"CLAIMS_HASH_KEYS": hash_key}),
        )
        with request_context(f"load-{uuid.uuid4()}"), factory() as session:
            seed(session, {name: PASSWORDS[var] for name, _role, var in DEMO_USERS
                           if var in PASSWORDS})  # fmt: skip
            session.commit()
            seed_story(session, ing)
            session.commit()
        engine.dispose()
        port = free_port()
        env = {
            **os.environ,
            "DATABASE_URL": app_database_url(owner_url, app_pw).render_as_string(
                hide_password=False
            ),
            "JWT_SECRET": "load-jwt-" + "x" * 48,
            "CLAIMS_FILE_KEYS": keys,
            "CLAIMS_HASH_KEYS": hash_key,
            "CLAIMS_STORAGE": "local",
            "CLAIMS_STORAGE_DIR": str(Path(tmp) / "store"),
            "APP_ENV": "demo",
            "LOGIN_RATE_LIMIT": "100000",  # twenty people sharing one address must be able to sign in
            "RECURRING_AUTO_ACCEPT_TENANTS": "demo",
        }
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "--factory", "claims_onboarding.app:create_app",
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning", "--no-access-log"],
            env=env, cwd=ROOT)  # fmt: skip
        try:
            for _ in range(120):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2)  # noqa: S310
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                raise SystemExit("the app did not start")
            results = Path(tmp) / "results.json"
            started = datetime.now(UTC)
            code = subprocess.call(
                [sys.executable, "-m", "locust", "-f", str(ROOT / "loadtest/locustfile.py"),
                 "--headless", "-u", str(args.users), "-r", "2", "-t", f"{args.minutes}m",
                 "--host", f"http://127.0.0.1:{port}", "--only-summary"],
                env={**env, "LOAD_USER": "demo/demo-analyst",
                     "LOAD_PASSWORD": PASSWORDS["DEMO_ANALYST_PASSWORD"],
                     "LOAD_RESULTS": str(results)}, cwd=ROOT)  # fmt: skip
            summary = json.loads(results.read_text("utf-8")) if results.exists() else {}
        finally:
            server.terminate()
            server.wait(timeout=30)
    verdict = "PASS" if code == 0 else "FAIL"
    text = "\n".join(
        [
            "# Load test results",
            "",
            f"Run {started.strftime('%Y-%m-%d %H:%M UTC')}, {args.users} concurrent users for "
            f"{args.minutes} minutes against a local stack: Postgres 16 (pgvector), the claims app as "
            "one uvicorn process on the least-privilege app role, the demo users and the walkthrough "
            "story. Not the free live host.",
            "",
            f"Machine: {hardware()}.",
            "",
            "Scenario (`loadtest/locustfile.py`): signed-in analysts, 1-3 s between actions; "
            "reads (screens, list and per-file API calls) about 94 %, an upload of a 25-row CSV about 6 %.",
            "",
            f"**Verdict: {verdict}** (targets: zero errors, read p95 under "
            f"{summary.get('target_read_p95_ms', 1000):.0f} ms)",
            "",
            "| Measure | Result |",
            "|---|---|",
            f"| Requests | {summary.get('requests')} |",
            f"| Failures | {summary.get('failures')} |",
            f"| Throughput | {summary.get('rps')} requests/s |",
            f"| Reads | {summary.get('reads')} (p50 {summary.get('read_p50_ms')} ms, "
            f"p95 {summary.get('read_p95_ms')} ms, p99 {summary.get('read_p99_ms')} ms) |",
            f"| Uploads | {summary.get('uploads')} (p95 {summary.get('upload_p95_ms')} ms) |",
            f"| Endpoints with failures | {summary.get('failure_names') or 'none'} |",
            "",
        ]
    )
    print(text)
    if args.write:
        args.write.write_text(text, "utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
