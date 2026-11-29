"""Notifications (Spec 1 Phase 7a; ADR 0017): file events to Slack, to subscribers (HMAC
signed) and to a GitHub Actions follow-up workflow.

Events are written to an outbox in the same transaction as the change they report,
delivered after commit, retried with backoff, and resent when the app starts (or by
``python -m claims_onboarding.notify retry``) while still pending. A failed delivery is
logged by code and never blocks the workflow. Payloads are counts and links only: no row
data, no rule details.
"""
