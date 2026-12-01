# syntax=docker/dockerfile:1.7
# Demo app image (ADR 0008). Multi-stage: build the venv and download the models with the
# SAME script Leapcell's build command runs (scripts/build_runtime.sh), then copy only the
# runtime pieces into a clean slim image that runs as a non-root user.
#
#   docker build -t ai-portfolio-demo .
#   docker compose up            # postgres + migrations job + app (see docker-compose.yml)
#
# No secrets are passed at build time. Behind a TLS-intercepting proxy, add
#   --secret id=ca,src=/path/to/ca-bundle.crt
# The bundle is mounted for the build step only and never stored in a layer.

# Base images are pinned by digest; Dependabot proposes updates weekly
# (.github/dependabot.yml). python:3.12-slim = Debian 13 "trixie", Python 3.12.16
# (2026-11-24). Keep the builder and runtime digests identical.

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS builder
# full (default) or light: the 512 MB profile, no local models (ADR 0008)
ARG RUNTIME_PROFILE=full
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY core core
COPY products products
COPY scripts scripts
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    RUNTIME_PROFILE="$RUNTIME_PROFILE" bash scripts/build_runtime.sh

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS runtime
# Debian security fixes published after the base image was built, and no pip at runtime
# (the app's venv doesn't need it; it only adds attack surface).
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip \
    && useradd --system --uid 10001 --user-group --no-create-home --home-dir /app app
WORKDIR /app
# Mount point for the local demo's claims file store (docker-compose `claimsstore` volume):
# a new named volume copies this directory's owner, so the app user can write to it.
RUN mkdir -p /claims-store && chown app:app /claims-store
COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/.models /app/.models
COPY --chown=app:app core/auth/demo_app.py core/auth/demo_app.py
COPY --chown=app:app scripts/start_runtime.sh scripts/migrate_and_bootstrap.py \
     scripts/seed_demo.py scripts/reset_demo.py scripts/seed_walkthrough.py scripts/
# The claims product's synthetic data and committed results (the packages are installed
# non-editable, so they can't find these next to their source; CLAIMS_*_DIR point here).
COPY --chown=app:app products/claims-onboarding/data/dictionary claims/data/dictionary
COPY --chown=app:app products/claims-onboarding/data/synthetic claims/data/synthetic
COPY --chown=app:app products/claims-onboarding/data/heldout claims/data/heldout
COPY --chown=app:app products/claims-onboarding/data/recurring claims/data/recurring
COPY --chown=app:app products/claims-onboarding/docs/*-results*.json products/claims-onboarding/docs/prices.json \
     products/claims-onboarding/docs/recorded-assistant-example.json claims/docs/
# the guardrails results the metrics screen reads (the PII recall table) and the profile comparison (the name recall table)
COPY --chown=app:app docs/guardrails-results.md docs/deploy-profiles.md \
     docs/independent-names-results.json claims/docs/
ENV PATH=/app/.venv/bin:$PATH \
    CLAIMS_DATA_DIR=/app/claims/data \
    CLAIMS_DOCS_DIR=/app/claims/docs \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    GUARD_MODEL_DIR=/app/.models \
    PORT=8080
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT','8080')}/healthz\", timeout=4)"]
CMD ["bash", "scripts/start_runtime.sh"]
