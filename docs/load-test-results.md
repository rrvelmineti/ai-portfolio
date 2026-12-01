# Load test results

Run 2026-12-01 13:02 UTC, 20 concurrent users for 10 minutes against a local stack: Postgres 16 (pgvector), the claims app as one uvicorn process on the least-privilege app role, the demo users and the walkthrough story. Not the free live host.

Machine: 4 CPUs, 15.7 GB RAM, Linux-6.18.44-fc-v1045-x86_64-with-glibc2.39, Python 3.12.3.

Scenario (`loadtest/locustfile.py`): signed-in analysts, 1-3 s between actions; reads (screens, list and per-file API calls) about 94 %, an upload of a 25-row CSV about 6 %.

**Verdict: PASS** (targets: zero errors, read p95 under 1000 ms)

| Measure | Result |
|---|---|
| Requests | 5997 |
| Failures | 0 |
| Throughput | 10.0 requests/s |
| Reads | 5606 (p50 12.0 ms, p95 25.0 ms, p99 55.0 ms) |
| Uploads | 331 (p95 76 ms) |
| Endpoints with failures | none |
