"""One-way sync of onboarding progress to HubSpot (Spec 1 Phase 7b; ADR 0018).

Each client is a HubSpot company and has one deal in an "Implementation" pipeline whose stage
follows the client's latest file. Counts and links only: no row data, no PII, no rule details.
Nothing syncs unless ``HUBSPOT_TOKEN`` and ``HUBSPOT_TENANT`` are both set (default-deny).
"""
